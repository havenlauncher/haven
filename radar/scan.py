"""radar: read-only scanner that flags bundled / co-signed pump.fun launches.

Watches every new pump launch over the RPC websocket. A launch is TRACKED when either
  - its metadata URI is not on IPFS (custom host: usually a scripted launch), or
  - outside SOL in the curve about 1 s after the create (minus the dev buy) is >= --min-bundle.
For tracked coins it records every curve trade for --window seconds, then fetches the first-slot
transactions and reports what the launch looked like:
  - how much outside SOL came in during the first slots, from how many wallets
  - how many of those transactions carried several buyers at once (multi-wallet bundles)
  - whether the dev wallet co-signed with the "outside" buyers (dev and buyers are one operator)
  - block0: which wallets other than the creator bought in the creation slot itself, how much SOL
    and supply they took, and whether that is exposed to pump's block0 fee (see radar/block0.py)
  - whether those first-slot wallets later sold together, and when the dev sold
  - market cap (in SOL) at fixed checkpoints, and the peak

It never signs, never sends, and needs no keys. Output is public on-chain data only.

  python -m radar                 # run until stopped, log to <data dir>/radar.jsonl
  python -m radar --report        # summarise the log
  python -m radar --report --json # block0 analysis of every logged launch, one JSON object per line

The public RPC websocket is heavily rate-limited; use your own endpoint (LAUNCHER_RPC_URL /
LAUNCHER_WS_URL) for anything beyond a quick look.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import json
import os
import statistics
import time

import websockets

from launcher import config
from launcher import solrpc as s

from . import block0

WS_URL = config.WS_URL
rpc = s.Rpc(url=config.RPC_URL, cache=False)
LOG = config.RADAR_LOG
SYSTEM = "11111111111111111111111111111111"
FRESH_CURVE_VSOL = 30 * 10 ** 9  # virtual SOL on a brand-new curve with no dev buy


def now() -> str:
    return time.strftime("%H:%M:%S")


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", flush=True)


def events_from_logs(logs: list[str]) -> list[tuple[str, dict]]:
    """All pump events in a transaction's logs (CreateEvent, TradeEvent, ...), decoded locally."""
    idl = s.IDLS[s.PUMP]
    stack: list[str] = []
    out = []
    for line in logs:
        if line.startswith("Program ") and " invoke [" in line:
            stack.append(line.split()[1])
        elif line.startswith("Program ") and (line.endswith(" success") or " failed" in line):
            if stack:
                stack.pop()
        elif line.startswith("Program data: ") and stack and stack[-1] == s.PUMP:
            try:
                raw = base64.b64decode(line[14:])
                name = idl.events.get(raw[:8])
                if name:
                    out.append((name, idl.decode_type(name, raw, 8)[0]))
            except Exception:  # noqa: BLE001
                continue
    return out


def vq(d: dict) -> int:
    return int(d.get("virtual_quote_reserves") or d.get("virtual_sol_reserves") or 0)


def vt(d: dict) -> int:
    return int(d.get("virtual_token_reserves") or 0)


def price(d: dict) -> float:
    """SOL per token (6 decimals) from reserves."""
    t = vt(d)
    return (vq(d) / 1e9) / (t / 1e6) if t else 0.0


def mc_sol(d: dict) -> float:
    return price(d) * 1e9


def call(method, params):
    for _ in range(4):
        try:
            return rpc.call(method, params)
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    return None


def curve_state(curve: str) -> dict | None:
    r = call("getAccountInfo", [curve, {"encoding": "base64", "commitment": "processed"}])
    v = (r or {}).get("value")
    if not v:
        return None
    _, st = s.decode_account(v["owner"], base64.b64decode(v["data"][0]))
    return st


def tx_info(sig: str) -> dict | None:
    tx = call("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "commitment": "confirmed"}])
    if not tx:
        return None
    keys = tx["transaction"]["message"]["accountKeys"]
    return {"version": str(tx.get("version")), "signers": [k["pubkey"] for k in keys if k.get("signer")],
            "slot": tx.get("slot")}


class Coin:
    def __init__(self, ev: dict, slot: int, t: float, sig: str, why: list[str]):
        self.ev, self.slot0, self.t0, self.sig, self.why = ev, slot, t, sig, why
        self.mint, self.dev = ev["mint"], ev["user"]
        self.curve = ev.get("bonding_curve") or s.bonding_curve_pda(ev["mint"])
        self.trades: list[dict] = []
        self.seen_sigs: set[str] = set()

    def add(self, sig: str, slot: int, t: float, e: dict) -> None:
        self.trades.append({"sig": sig, "slot": slot, "dt": round(t - self.t0, 2), "user": e["user"],
                            "buy": bool(e["is_buy"]), "sol": int(e["sol_amount"]) / 1e9,
                            "mc": round(mc_sol(e), 2)})


class Hub:
    """One shared websocket for all curve subscriptions (providers reject many parallel sockets)."""
    def __init__(self):
        self.ws = None
        self.next_id = 1000
        self.pending: dict[int, Coin] = {}   # request id -> coin
        self.subs: dict[int, Coin] = {}      # subscription id -> coin
        self.lock = asyncio.Lock()

    async def run(self) -> None:
        while True:
            try:
                async with websockets.connect(WS_URL, ping_interval=20, max_size=2 ** 23) as ws:
                    self.ws = ws
                    for c in list(self.subs.values()):   # resubscribe after a reconnect
                        await self._send_sub(c)
                    self.subs.clear()
                    async for msg in ws:
                        m = json.loads(msg)
                        if "id" in m and m["id"] in self.pending:
                            c = self.pending.pop(m["id"])
                            if isinstance(m.get("result"), int):
                                self.subs[m["result"]] = c
                                c.sub_id = m["result"]
                            continue
                        p = m.get("params") or {}
                        c = self.subs.get(p.get("subscription"))
                        if not c:
                            continue
                        res = p.get("result") or {}
                        v = res.get("value") or {}
                        if not v or v.get("err"):
                            continue
                        sig = v.get("signature")
                        if sig in c.seen_sigs:
                            continue
                        c.seen_sigs.add(sig)
                        slot = (res.get("context") or {}).get("slot")
                        for n, e in events_from_logs(v.get("logs") or []):
                            if n == "TradeEvent" and e.get("mint") == c.mint:
                                c.add(sig, slot, time.time(), e)
            except Exception as e:  # noqa: BLE001
                log(f"hub socket dropped ({type(e).__name__}); reconnecting")
                self.ws = None
                await asyncio.sleep(1)

    async def _send_sub(self, c: Coin) -> None:
        self.next_id += 1
        self.pending[self.next_id] = c
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": "logsSubscribe",
                                       "params": [{"mentions": [c.curve]}, {"commitment": "processed"}]}))

    async def subscribe(self, c: Coin) -> None:
        for _ in range(50):
            if self.ws is not None:
                break
            await asyncio.sleep(0.1)
        async with self.lock:
            await self._send_sub(c)

    async def unsubscribe(self, c: Coin) -> None:
        sid = getattr(c, "sub_id", None)
        self.subs.pop(sid, None)
        if sid is not None and self.ws is not None:
            try:
                async with self.lock:
                    self.next_id += 1
                    await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": "logsUnsubscribe", "params": [sid]}))
            except Exception:  # noqa: BLE001
                pass


HUB = Hub()


async def track(c: Coin, a) -> None:
    """Curve subscription on the shared hub for --window seconds, then backfill the first slots and score."""
    try:
        await HUB.subscribe(c)
        await asyncio.sleep(max(0, c.t0 + a.window - time.time()))
    except Exception as e:  # noqa: BLE001
        log(f"   track {c.mint[:6]} error: {type(e).__name__}")
    finally:
        await HUB.unsubscribe(c)
    await asyncio.to_thread(backfill_and_score, c, a)


def backfill_and_score(c: Coin, a) -> None:
    # first slots: we subscribed after the create, so fetch those txs directly (versions, signers, trades)
    sigs, before = [], None
    for _ in range(10):  # page back until we reach the create slot
        opts = {"limit": 1000}
        if before:
            opts["before"] = before
        page = call("getSignaturesForAddress", [c.curve, opts]) or []
        if not page:
            break
        sigs += page
        before = page[-1]["signature"]
        if page[-1]["slot"] <= c.slot0 or len(page) < 1000:
            break
    reached_create = bool(sigs) and (sigs[-1]["slot"] <= c.slot0 or any(x["signature"] == c.sig for x in sigs))
    sigs = sorted([x for x in sigs if not x.get("err")], key=lambda x: x["slot"])
    # the create transaction's own slot is the authoritative block0 (the websocket slot is the fallback)
    c.slot0 = next((x["slot"] for x in sigs if x["signature"] == c.sig), c.slot0)
    early = [x for x in sigs if x["slot"] - c.slot0 <= 2]
    first_slot = []
    raw_txs = []   # full signer lists + trades, for the block0 analysis
    for x in early[:40]:
        tx = call("getTransaction", [x["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "commitment": "confirmed"}])
        if not tx:
            continue
        signers = [k["pubkey"] for k in tx["transaction"]["message"]["accountKeys"] if k.get("signer")]
        evs = s.tx_events(tx)
        trades = [e for e in evs if e["event"] == "TradeEvent" and e.get("mint") == c.mint]
        raw_txs.append({"sig": x["signature"], "slot": x["slot"], "signers": signers,
                        "trades": [{"user": e["user"], "is_buy": bool(e["is_buy"]), "sol_amount": int(e["sol_amount"]),
                                    "token_amount": int(e.get("token_amount") or 0)} for e in trades]})
        if x["signature"] not in c.seen_sigs:
            c.seen_sigs.add(x["signature"])
            for e in trades:
                c.add(x["signature"], x["slot"], (x.get("blockTime") or c.t0), e)
                c.trades[-1]["dt"] = max(0.0, (x["slot"] - c.slot0) * 0.4)
        first_slot.append({"sig": x["signature"][:12], "slot_off": x["slot"] - c.slot0, "version": str(tx.get("version")),
                           "signers": len(signers), "buyers": len({e["user"] for e in trades if e["is_buy"]}),
                           "sol_in": round(sum(e["sol_amount"] for e in trades if e["is_buy"]) / 1e9, 3),
                           "has_dev": c.dev in signers})
    c.trades.sort(key=lambda r: (r["slot"] or 0, r["dt"]))
    row = score(c, first_slot)
    n_block0 = sum(1 for x in sigs if x["slot"] == c.slot0)
    b0 = block0.analyze(c.dev, c.slot0, raw_txs, bps=getattr(a, "block0_fee_bps", None), created_at=c.t0,
                        total_supply=c.ev.get("token_total_supply"),
                        complete=reached_create and n_block0 == sum(1 for r in raw_txs if r["slot"] == c.slot0))
    row["block0"] = b0
    row["block0_fee_exposed"] = b0["block0_fee_exposed"]
    if b0["block0_fee_exposed"]:
        row["flags"].append("block0-outside-buy")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    log(f"DONE ${c.ev.get('symbol')} {c.mint[:6]}… flags [{','.join(row['flags']) or 'none'}] · first slots: "
        f"{row['slot0_outside_sol']:.1f} SOL from {row['slot0_outside_wallets']} wallets in {row['slot0_multi_txs']} multi-buyer txs · "
        f"dev sell: {'none seen' if row['dev_sell_dt'] is None else str(row['dev_sell_dt']) + 's'} · "
        f"peak: {'no trades seen' if row['peak_mc_sol'] is None else str(row['peak_mc_sol']) + ' SOL mc at +' + str(row['peak_dt']) + 's'}")
    log(f"   {block0.summary(b0)}")


def score(c: Coin, first_slot: list[dict]) -> dict:
    T = c.trades

    def early(t):
        return t["slot"] is not None and t["slot"] - c.slot0 <= 2   # first ~1.2 s

    s0_users = {t["user"] for t in T if t["buy"] and early(t) and t["user"] != c.dev}
    s0_sol = sum(t["sol"] for t in T if t["buy"] and early(t) and t["user"] != c.dev)
    dev_sell = next((t["dt"] for t in T if t["user"] == c.dev and not t["buy"]), None)
    checkpoints = {}
    for cp in (1, 3, 5, 10, 20, 30, 45, 60, 90, 120, 180):
        upto = [t for t in T if t["dt"] <= cp]
        checkpoints[cp] = upto[-1]["mc"] if upto else None
    peak = max(T, key=lambda t: t["mc"]) if T else None
    ci = tx_info(c.sig)
    create_v = ci["version"] if ci else None
    # dev wallet signed the same transaction as the first-slot "outside" buyers
    s0_dev_cosign = any(f["has_dev"] and f["signers"] > 2 for f in first_slot)
    # later exits where several first-slot wallets sell inside one transaction
    by_sig = collections.defaultdict(set)
    for t in T:
        by_sig[t["sig"]].add(t["user"])
    cosigned_exit = any(len(us & (s0_users | {c.dev})) >= 3 and any((not t["buy"]) for t in T if t["sig"] == sg)
                        for sg, us in by_sig.items())
    multi = sum(1 for f in first_slot if f["buyers"] >= 2)
    flags = list(c.why)
    if multi:
        flags.append("multi-buyer-tx")
    if s0_dev_cosign:
        flags.append("dev-cosigned-bundle")
    if cosigned_exit:
        flags.append("cosigned-exit")
    if dev_sell is not None and dev_sell <= 30:
        flags.append("fast-dev-sell")
    return {"t": c.t0, "mint": c.mint, "name": c.ev.get("name"), "symbol": c.ev.get("symbol"), "dev": c.dev,
            "uri": c.ev.get("uri"), "why": c.why, "flags": flags, "create_version": create_v,
            "dev_buy": next((t["sol"] for t in T if t["user"] == c.dev and t["buy"]), None), "dev_sell_dt": dev_sell,
            "slot0_outside_sol": round(s0_sol, 3), "slot0_outside_wallets": len(s0_users),
            "slot0_multi_txs": multi, "first_slot_txs": first_slot,
            "cosigned": s0_dev_cosign or cosigned_exit, "dev_cosigned_bundle": s0_dev_cosign,
            "cosigned_exit": cosigned_exit, "mc_sol": checkpoints,
            "peak_mc_sol": peak["mc"] if peak else None, "peak_dt": peak["dt"] if peak else None, "trades": len(T)}


async def main_loop(a) -> None:
    tasks: set[asyncio.Task] = set()
    seen: set[str] = set()
    n_creates = 0
    asyncio.ensure_future(HUB.run())
    log(f"radar ({config.rpc_label()} RPC): watching every pump launch · track if non-IPFS uri or outside SOL >= "
        f"{a.min_bundle} at ~1s · window {a.window}s · read-only")
    while True:
        try:
            async with websockets.connect(WS_URL, ping_interval=20, max_size=2 ** 23) as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                                          "params": [{"mentions": [s.PUMP]}, {"commitment": "processed"}]}))
                async for msg in ws:
                    m = json.loads(msg)
                    res = ((m.get("params") or {}).get("result") or {})
                    v = res.get("value") or {}
                    if not v or v.get("err"):
                        continue
                    logs = v.get("logs") or []
                    if not any("Instruction: Create" in line for line in logs):
                        continue
                    evs = events_from_logs(logs)
                    ev = next((e for n, e in evs if n == "CreateEvent"), None)
                    if not ev or ev["mint"] in seen:
                        continue
                    if ev.get("quote_mint") not in (None, s.WSOL, SYSTEM):
                        continue
                    seen.add(ev["mint"])
                    n_creates += 1
                    slot = (res.get("context") or {}).get("slot")
                    dev_trade = next((e for n, e in evs if n == "TradeEvent" and e.get("user") == ev["user"] and e.get("is_buy")), None)
                    tk = asyncio.ensure_future(classify(ev, dev_trade, slot, time.time(), v.get("signature"), a))
                    tasks.add(tk)
                    tk.add_done_callback(tasks.discard)
                    if n_creates % 500 == 0:
                        log(f"   {n_creates} launches seen, {len(tasks)} tasks open")
        except (websockets.ConnectionClosed, websockets.InvalidStatus, OSError) as e:
            log(f"websocket dropped ({type(e).__name__}); reconnecting")
            await asyncio.sleep(2)


async def classify(ev: dict, dev_trade: dict | None, slot: int, t: float, sig: str, a) -> None:
    uri = (ev.get("uri") or "").lower()
    why = []
    if uri and "ipfs" not in uri:
        why.append("custom-uri")
    await asyncio.sleep(1.0)
    curve = ev.get("bonding_curve") or s.bonding_curve_pda(ev["mint"])
    st = await asyncio.to_thread(curve_state, curve)
    base = vq(dev_trade) if dev_trade else FRESH_CURVE_VSOL
    outside = ((vq(st) - base) / 1e9) if st else 0
    if outside >= a.min_bundle:
        why.append(f"bundle{outside:.0f}")
    if not why:
        return
    log(f"TRACK ${ev.get('symbol')} {ev.get('name')!r} {ev['mint']} [{','.join(why)}] uri {uri[:40]}")
    await track(Coin(ev, slot, t - 0.05, sig, why), a)


def report(as_json: bool = False) -> None:
    if not os.path.exists(LOG):
        print(f"no log yet at {LOG}: run `python -m radar` first")
        return
    with open(LOG, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    bps = block0.fee_bps()   # rows logged before the rate was set are re-estimated at today's BLOCK0_FEE_BPS
    for r in rows:
        if r.get("block0"):
            r["block0"] = block0.reprice(r["block0"], bps)
    if as_json:
        for r in rows:
            print(json.dumps({"mint": r["mint"], "symbol": r.get("symbol"), "dev": r.get("dev"), "t": r.get("t"),
                              "block0_fee_exposed": r.get("block0_fee_exposed"), "block0": r.get("block0")}))
        return
    print(f"{len(rows)} tracked launches in {LOG}")
    groups = {
        "dev co-signed with first-slot buyers": [r for r in rows if r.get("dev_cosigned_bundle")],
        "first-slot wallets sold together": [r for r in rows if r.get("cosigned_exit")],
        "outside SOL >= 8 in the first slots": [r for r in rows if r["slot0_outside_sol"] >= 8],
        "custom metadata host, no bundle": [r for r in rows if "custom-uri" in r["why"] and r["slot0_outside_sol"] < 8],
        "dev sold within 30 s": [r for r in rows if "fast-dev-sell" in r.get("flags", [])],
        "block0 fee exposed (non-dev buys in the creation slot)": [r for r in rows if r.get("block0_fee_exposed")],
    }
    for g, rs in groups.items():
        print(f"\n== {g}: {len(rs)}")
        pk = [r["peak_mc_sol"] for r in rs if r.get("peak_mc_sol")]
        if pk:
            print(f"   peak market cap (SOL): median {statistics.median(pk):.1f}, max {max(pk):.1f}")
        ds = [r["dev_sell_dt"] for r in rs if r.get("dev_sell_dt") is not None]
        if ds:
            print(f"   dev sold in {len(ds)}/{len(rs)}, median {statistics.median(ds):.1f} s after the create")
        if g.startswith("block0") and rs:
            bs = [r["block0"] for r in rs]
            print(f"   {sum(b['outside_sol'] for b in bs):.2f} SOL from {sum(b['outside_wallets'] for b in bs)} wallets · "
                  f"co-signed with the dev in {sum(1 for b in bs if b['cosigned_with_dev'])}/{len(bs)} · fee {bs[-1]['fee_rate']}"
                  + ("" if bs[-1]["est_fee_sol"] is None else f", est. {sum(b['est_fee_sol'] or 0 for b in bs):.4f} SOL total"))
    print("\nlast 15:")
    for r in rows[-15:]:
        print(f"  {time.strftime('%H:%M', time.localtime(r['t']))} {str(r['symbol'])[:10]:10} {r['mint'][:6]} "
              f"first-slot {r['slot0_outside_sol']:5.1f} SOL / {r['slot0_outside_wallets']} wallets · "
              f"flags {','.join(r.get('flags', [])) or 'none'} · peak "
              + ("n/a" if r['peak_mc_sol'] is None else f"{r['peak_mc_sol']} SOL @ {r['peak_dt']}s"))
        if r.get("block0"):
            print(f"        {block0.summary(r['block0'])}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m radar", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--min-bundle", type=float, default=5.0, help="outside SOL at ~1s that makes a launch tracked")
    ap.add_argument("--window", type=int, default=180, help="seconds to record each tracked coin")
    ap.add_argument("--report", action="store_true", help="summarise the log and exit")
    ap.add_argument("--json", action="store_true", help="with --report: print the block0 analysis per launch as JSON lines")
    a = ap.parse_args()
    try:
        a.block0_fee_bps = block0.fee_bps()   # BLOCK0_FEE_BPS; None = rate not announced
    except ValueError as e:
        ap.error(str(e))
    if a.report:
        report(a.json)
        return
    log(f"block0 fee rate: {block0.rate_label(a.block0_fee_bps)}"
        + ("" if a.block0_fee_bps is not None else " (set BLOCK0_FEE_BPS once pump.fun publishes it)"))
    try:
        asyncio.run(main_loop(a))
    except KeyboardInterrupt:
        log("stopped")


if __name__ == "__main__":
    main()
