"""autosell: OPTIONAL. Sell your OWN dev wallet's bag N seconds after your OWN pump.fun launch.

Off by default and never started by anything else unless you tick the box in the local UI.
It only ever signs for wallets whose private key you give it, and only sells the token that
wallet itself just created. It cannot touch anybody else's tokens.

Be clear-eyed about what this is: a dev selling seconds after launch is public on-chain, most
trackers flag it, and the radar in this repo flags it too. If you are building a coin you want
people to hold, leave this off.

  python -m autosell --dry                 # detect + build + SIMULATE only, never sends
  python -m autosell --test-live 3         # no keys: watch any new pump launch and simulate a
                                           # dev sell for 3 of them (end-to-end check, read-only)
  python -m autosell --delay 2 --slippage 30   # live: prompts for the key(s), input hidden

Keys: paste one base58 private key per prompt (input hidden), empty line to finish. Keys are held
in memory for the life of the process and are never written to disk, logged or sent anywhere.
--keys-file reads one key per line from a file you manage yourself (keep it out of any repo).

How it works: it subscribes to the wallet over the RPC websocket. When that wallet's create
lands, the sell (pump sell_v3 on the bonding curve) is pre-signed from the create's own logs
(bag size + curve reserves from the dev-buy TradeEvent, blockhash cached in the background), then
sent after --delay seconds and re-sent every 0.4 s until it lands.
  --wait-buys --min-buy 0.1 --delay 1.5    # fire on the first outside buy >= 0.1 SOL, or at 1.5 s
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import json
import os
import random
import sys
import threading
import time
import urllib.request

import websockets
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from launcher import config
from launcher import solrpc as s

P = Pubkey.from_string
LOG_FILE = config.AUTOSELL_LOG
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SYSTEM = "11111111111111111111111111111111"
COMPUTE = "ComputeBudget111111111111111111111111111111"
SELL_V3 = bytes([28, 146, 222, 119, 38, 196, 105, 213])
GLOBAL = s.pda([b"global"], s.PUMP)
FEE_CONFIG = s.pda([b"fee_config", s.pk(s.PUMP)], s.PUMP_FEES)
EVT = s.pda([b"__event_authority"], s.PUMP)

RPC_URL = config.RPC_URL
WS_URL = config.WS_URL
rpc = s.Rpc(url=RPC_URL, cache=False)


def now() -> str:
    return time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", flush=True)


def ata(owner: str, mint: str, prog: str) -> str:
    return s.pda([s.pk(owner), s.pk(prog), s.pk(mint)], s.ATA_PROGRAM)


# ---- decode CreateEvent straight from websocket logs (no getTransaction round trip) ----------
def create_from_logs(logs: list[str]) -> dict | None:
    idl = s.IDLS[s.PUMP]
    stack: list[str] = []
    for line in logs:
        if line.startswith("Program ") and " invoke [" in line:
            stack.append(line.split()[1])
        elif line.startswith("Program ") and (line.endswith(" success") or " failed" in line):
            if stack:
                stack.pop()
        elif line.startswith("Program data: ") and stack and stack[-1] == s.PUMP:
            try:
                raw = base64.b64decode(line[14:])
            except Exception:
                continue
            if idl.events.get(raw[:8]) == "CreateEvent":
                v, _ = idl.decode_type("CreateEvent", raw, 8)
                return v
    return None


def events_from_logs(logs: list[str]) -> list[tuple[str, dict]]:
    """All pump events in a tx's logs (CreateEvent, TradeEvent, ...), decoded locally."""
    idl = s.IDLS[s.PUMP]
    stack: list[str] = []
    out: list[tuple[str, dict]] = []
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
            except Exception:
                continue
    return out


class Blockhash:
    """Keeps a fresh blockhash in memory so signing the sell needs no RPC round trip."""
    def __init__(self, every: float = 1.0):
        self.value: str | None = None
        self.every = every
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                self.value = rpc.call("getLatestBlockhash", [{"commitment": "processed"}])["value"]["blockhash"]
            except Exception:
                pass
            time.sleep(self.every)

    def get(self) -> str:
        while not self.value:
            time.sleep(0.02)
        return self.value


BH: Blockhash | None = None
PUBLIC_RPC = config.PUBLIC_RPC


# ---- sell -------------------------------------------------------------------------------------
def vquote(d: dict) -> int:
    """Curve SOL side. New pump curves/events call it virtual_quote_reserves, older ones virtual_sol_reserves."""
    return int(d.get("virtual_quote_reserves") or d.get("virtual_sol_reserves") or 0)


def curve_state(curve: str) -> dict | None:
    r = rpc.call("getAccountInfo", [curve, {"encoding": "base64", "commitment": "processed"}])
    v = (r or {}).get("value")
    if not v:
        return None
    _, st = s.decode_account(v["owner"], base64.b64decode(v["data"][0]))
    return st


def token_balance(acct: str) -> int:
    try:
        r = rpc.call("getTokenAccountBalance", [acct, {"commitment": "processed"}])
    except Exception:
        return 0
    return int(((r or {}).get("value") or {}).get("amount") or 0)


def sell_ix(user: str, mint: str, base_prog: str, amount: int, min_out: int) -> Instruction:
    curve = s.bonding_curve_pda(mint)
    accts = [
        (GLOBAL, False), (mint, False), (s.WSOL, False), (base_prog, False), (TOKEN, False),
        (curve, True), (ata(curve, mint, base_prog), True), (ata(curve, s.WSOL, TOKEN), True),
        (user, True), (ata(user, mint, base_prog), True), (ata(user, s.WSOL, TOKEN), True),
        (s.pda([b"user_volume_accumulator", s.pk(user)], s.PUMP), True), (FEE_CONFIG, False),
        (random.choice(BUYBACK), True), (SYSTEM, False), (EVT, False), (s.PUMP, False)]
    metas = [AccountMeta(P(a), a == user, w) for a, w in accts]
    return Instruction(P(s.PUMP), SELL_V3 + amount.to_bytes(8, "little") + min_out.to_bytes(8, "little"), metas)


def cu_ixs(price: int, limit: int = 150_000) -> list[Instruction]:
    return [Instruction(P(COMPUTE), bytes([2]) + limit.to_bytes(4, "little"), []),
            Instruction(P(COMPUTE), bytes([3]) + price.to_bytes(8, "little"), [])]


def quote(st: dict, amount: int) -> int:
    vs = st.get("virtual_quote_reserves") or st.get("virtual_sol_reserves"); vt = st["virtual_token_reserves"]
    gross = vs - vs * vt // (vt + amount)
    return int(gross * (1 - 0.0125))


def build_tx(user: str, ixs: list, kp: Keypair | None) -> VersionedTransaction:
    bh = BH.get() if BH else rpc.call("getLatestBlockhash", [{"commitment": "processed"}])["value"]["blockhash"]
    msg = MessageV0.try_compile(P(user), ixs, [], Hash.from_string(bh))
    if kp:
        return VersionedTransaction(msg, [kp])
    return VersionedTransaction.populate(msg, [Signature.default()] * msg.header.num_required_signatures)


def simulate(tx: VersionedTransaction) -> tuple[bool, str]:
    v = rpc.call("simulateTransaction", [base64.b64encode(bytes(tx)).decode(),
                                         {"encoding": "base64", "sigVerify": False,
                                          "replaceRecentBlockhash": True, "commitment": "processed"}])["value"]
    if v.get("err"):
        errs = [l for l in (v.get("logs") or []) if "rror" in l or "failed" in l][-2:]
        return False, f"{v['err']} {' | '.join(errs)}"
    return True, f"ok ({v.get('unitsConsumed')} CU)"


def _post(url: str, method: str, params: list, timeout: float = 3) -> dict:
    req = urllib.request.Request(url, data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def broadcast(raw: str) -> None:
    """Fire the same signed tx at the configured RPC + the public RPC at once (whichever forwards first wins)."""
    p = [raw, {"encoding": "base64", "skipPreflight": True, "maxRetries": 0}]
    for url in dict.fromkeys((RPC_URL, PUBLIC_RPC)):
        threading.Thread(target=lambda u=url: _safe(_post, u, "sendTransaction", p), daemon=True).start()


def _safe(f, *a):
    try:
        return f(*a)
    except Exception:
        return None


def send_and_confirm(tx: VersionedTransaction, timeout: float = 15) -> tuple[bool, str, int | None, float]:
    """Returns (ok, sig, landed slot, seconds from first send to seen landed)."""
    raw = base64.b64encode(bytes(tx)).decode()
    sig = str(tx.signatures[0])
    t0 = time.time(); t_end = t0 + timeout; last = 0.0
    while time.time() < t_end:
        if time.time() - last >= 0.4:
            broadcast(raw); last = time.time()
        time.sleep(0.15)
        st = (_safe(_post, RPC_URL, "getSignatureStatuses", [[sig]]) or {}).get("result", {}).get("value", [None])[0]
        if st and st.get("confirmationStatus") in ("confirmed", "finalized", "processed"):
            return (st.get("err") is None), sig, st.get("slot"), round(time.time() - t0, 2)
    return False, sig, None, round(time.time() - t0, 2)


def do_sell(user: str, kp: Keypair | None, mint: str, base_prog: str, a, live: bool) -> dict:
    out = {"wallet": user, "mint": mint, "t": time.time()}
    acct = ata(user, mint, base_prog)
    amount = token_balance(acct)
    if not amount:
        log("   no tokens in the dev wallet (already sold?) - skipping"); out["result"] = "no tokens"; return out
    st = curve_state(s.bonding_curve_pda(mint))
    if not st or st.get("complete"):
        log("   curve complete/migrated - this tool only sells on the bonding curve; sell manually"); out["result"] = "migrated"; return out
    for attempt, slip in enumerate((a.slippage, 95)):
        exp = quote(st, amount)
        min_out = int(exp * (1 - slip / 100))
        ixs = cu_ixs(a.cu_price) + [sell_ix(user, mint, base_prog, amount, min_out)]
        tx = build_tx(user, ixs, kp if live else None)
        if not live:
            ok, msg = simulate(tx)
            log(f"   SIMULATED sell {amount / 1e6:,.0f} tokens, expect ~{exp / 1e9:.4f} SOL (min {min_out / 1e9:.4f}): {msg}")
            out.update(result="sim ok" if ok else "sim fail", expected=exp / 1e9, detail=msg)
            return out
        ok, sig, slot, secs = send_and_confirm(tx)
        log(f"   {'SOLD' if ok else 'FAILED'} attempt {attempt + 1} (slippage {slip}%), expected ~{exp / 1e9:.4f} SOL, slot {slot}, {secs}s after send  {s.solscan_tx(sig)}")
        out.update(result="sold" if ok else "failed", sig=sig, expected=exp / 1e9, slippage=slip, landed_slot=slot, send_to_land=secs)
        if ok:
            return out
        st = curve_state(s.bonding_curve_pda(mint)) or st
        amount = token_balance(acct) or amount
    return out


def prebuild(user: str, kp: Keypair | None, mint: str, base_prog: str, dev_trade: dict, a) -> tuple[VersionedTransaction, int, int]:
    """Sign the sell straight from the create tx's own TradeEvent: bag size + curve reserves are in the
    logs, the blockhash is cached, so this makes zero RPC calls (a few ms)."""
    amount = int(dev_trade["token_amount"])
    st = {"virtual_sol_reserves": vquote(dev_trade), "virtual_token_reserves": int(dev_trade["virtual_token_reserves"])}
    exp = quote(st, amount)
    min_out = int(exp * (1 - a.slippage / 100))
    tx = build_tx(user, cu_ixs(a.cu_price) + [sell_ix(user, mint, base_prog, amount, min_out)], kp)
    return tx, amount, exp


class BuyWatch:
    """A second websocket opened before the launch, so watching the curve costs one subscribe (~1 RTT), not a new TLS connect."""
    def __init__(self):
        self.ws = None

    async def warm(self) -> None:
        try:
            if self.ws is None or self.ws.state.name != "OPEN":
                self.ws = await websockets.connect(WS_URL, ping_interval=20, max_size=2 ** 22)
        except Exception as e:
            log(f"   buy-watch socket failed to open ({e})"); self.ws = None


BW = BuyWatch()


async def _buys(curve: str, dev: str, a) -> str:
    await BW.warm()
    ws = BW.ws
    await ws.send(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "logsSubscribe",
                              "params": [{"mentions": [curve]}, {"commitment": "processed"}]}))
    # buys that landed before the subscription was live (e.g. same slot as the create)
    st = await asyncio.to_thread(curve_state, curve)
    if st and a._dev_vsol and vquote(st) - a._dev_vsol >= a.min_buy * 1e9:
        return f"buys already in ({(vquote(st) - a._dev_vsol) / 1e9:.3f} SOL)"
    while True:
        v = (((json.loads(await ws.recv()).get("params") or {}).get("result") or {}).get("value")) or {}
        if not v or v.get("err"):
            continue
        for name, e in events_from_logs(v.get("logs") or []):
            if name == "TradeEvent" and e.get("is_buy") and e.get("user") != dev and int(e["sol_amount"]) >= a.min_buy * 1e9:
                return f"outside buy {int(e['sol_amount']) / 1e9:.3f} SOL by {e['user'][:6]}…"


async def wait_for_buys(curve: str, dev: str, a, t_seen: float) -> str:
    """Return on the first outside buy >= --min-buy, or at --delay after the create, whichever is first (hard cap)."""
    left = max(0.0, t_seen + a.delay - time.time())
    try:
        return await asyncio.wait_for(_buys(curve, dev, a), timeout=left)
    except asyncio.TimeoutError:
        return "delay cap"
    except Exception as e:
        log(f"   buy watch failed ({e}); falling back to the delay")
        await asyncio.sleep(max(0, t_seen + a.delay - time.time()))
        return "delay cap (watch failed)"
    finally:
        old, BW.ws = BW.ws, None
        if old is not None:
            asyncio.ensure_future(_close_quietly(old))   # never wait on the close handshake before firing
        asyncio.ensure_future(BW.warm())


async def _close_quietly(ws) -> None:
    try:
        await ws.close()
    except Exception:
        pass


async def handle_launch(a, keys, live: bool, ev: dict, events: list, create_slot: int | None, t_seen: float) -> dict:
    user, mint = ev["user"], ev["mint"]
    base_prog = ev.get("token_program") or TOKEN22
    kp = keys.get(user)
    dev_trade = next((e for n, e in events if n == "TradeEvent" and e.get("is_buy") and e.get("user") == user), None)
    row = {"wallet": user, "mint": mint, "symbol": ev.get("symbol"), "name": ev.get("name"), "create_slot": create_slot,
           "delay": a.delay, "trigger_mode": "buys" if a.wait_buys else "timer", "mode": "live" if live else "dry"}
    if not dev_trade:
        log("   no dev buy in the create tx: using the slow path")
        await asyncio.sleep(max(0, a.delay - (time.time() - t_seen)))
        row.update(await asyncio.to_thread(do_sell, user, kp, mint, base_prog, a, live))
        return row
    t0 = time.time()
    tx, amount, exp = prebuild(user, kp if live else None, mint, base_prog, dev_trade, a)
    row["prebuild_ms"] = round((time.time() - t0) * 1000, 1)
    log(f"   sell pre-signed in {row['prebuild_ms']} ms: {amount / 1e6:,.0f} tokens, floor quote ~{exp / 1e9:.4f} SOL")
    if a.wait_buys:
        a._dev_vsol = vquote(dev_trade)
        why = await wait_for_buys(ev.get("bonding_curve") or s.bonding_curve_pda(mint), user, a, t_seen)
    else:
        await asyncio.sleep(max(0, a.delay - (time.time() - t_seen)))
        why = "timer"
    row["trigger"] = why
    row["fire_after_seen"] = round(time.time() - t_seen, 3)
    log(f"   FIRE ({why}) {row['fire_after_seen']}s after seeing the create")
    if not live:
        ok, msg = await asyncio.to_thread(simulate, tx)
        log(f"   SIMULATED: {msg}")
        row.update(result="sim ok" if ok else "sim fail", expected=exp / 1e9, detail=msg)
        return row
    ok, sig, slot, secs = await asyncio.to_thread(send_and_confirm, tx, 6)
    row.update(sig=sig, landed_slot=slot, send_to_land=secs, expected=exp / 1e9)
    if ok:
        gap = (slot - create_slot) if (slot and create_slot) else None
        row.update(result="sold", slots_after_create=gap)
        log(f"   SOLD in slot {slot} = {gap} slots (~{gap * 0.4:.1f}s) after the create; {secs}s send->land  {s.solscan_tx(sig)}" if gap is not None
            else f"   SOLD, {secs}s send->land  {s.solscan_tx(sig)}")
        return row
    log("   fast sell did not land: retrying on the slow path (fresh quote, then 95% slippage)")
    row.update(await asyncio.to_thread(do_sell, user, kp, mint, base_prog, a, live))
    return row


# ---- main loop --------------------------------------------------------------------------------
BUYBACK: list[str] = []


def load_buyback() -> None:
    acc = rpc.account(GLOBAL)
    _, g = s.decode_account(acc["owner"], acc["data"])
    BUYBACK[:] = [x for x in g.get("buyback_fee_recipients", []) if x != SYSTEM]
    if not BUYBACK:
        raise RuntimeError("pump Global has no buyback fee recipients (IDL out of date?)")


def read_keys(a) -> dict[str, Keypair]:
    keys: dict[str, Keypair] = {}
    if a.keys_file:
        for n, line in enumerate(open(a.keys_file, encoding="utf-8-sig"), 1):
            k = line.strip()
            if not k:
                continue
            try:
                kp = Keypair.from_base58_string(k); keys[str(kp.pubkey())] = kp
            except Exception:
                log(f"keys file line {n}: not a base58 private key, skipped")  # never log the line itself
        return keys
    print("Paste YOUR dev wallet private key(s), base58 (input hidden, kept in memory only). Empty line when done.")
    while True:
        k = getpass.getpass(f"key {len(keys) + 1}: ").strip()
        if not k:
            break
        try:
            kp = Keypair.from_base58_string(k)
        except Exception:
            print("  not a valid base58 private key, try again"); continue
        keys[str(kp.pubkey())] = kp
        print(f"  ok: {kp.pubkey()}")
    return keys


def record(row: dict) -> None:
    """Append one result row (public data only: wallet pubkey, mint, signature, timings)."""
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


async def reload_keys(a, keys: dict, targets: list, ws) -> None:
    """Re-read --keys-file every second; arm any new wallet on the open websocket (fresh wallet per launch)."""
    while True:
        await asyncio.sleep(1)
        try:
            lines = [l.strip() for l in open(a.keys_file, encoding="utf-8-sig") if l.strip()]
        except OSError:
            continue
        for l in lines:
            try:
                kp = Keypair.from_base58_string(l)
            except Exception:
                continue
            pub = str(kp.pubkey())
            if pub in keys:
                continue
            # subscribe first; only count the wallet as armed once the send went through
            try:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 100 + len(targets) + 1, "method": "logsSubscribe",
                                      "params": [{"mentions": [pub]}, {"commitment": "processed"}]}))
            except Exception as e:
                log(f"could not arm {pub[:6]}… ({e}); it arms on reconnect")
                return  # socket is dead; the main loop reconnects and starts a fresh loader
            keys[pub] = kp; targets.append(pub)
            bal = (await asyncio.to_thread(rpc.call, "getBalance", [pub]))["value"]
            log(f"NEW WALLET armed: {pub}  balance {bal / 1e9:.4f} SOL")


async def watch(a, keys: dict[str, Keypair]) -> None:
    live = not a.dry and not a.test_live
    targets = list(keys) if not a.test_live else [s.PUMP]
    done: set[str] = set()
    remaining = a.test_live or 0
    log(f"{'LIVE' if live else 'DRY RUN / simulate only'} · delay {a.delay}s · slippage {a.slippage}% · "
        f"watching {'every new pump launch' if a.test_live else ', '.join(t[:6] + '…' for t in targets)}")
    reloader = None
    while True:
        try:
            if reloader:
                reloader.cancel()  # the old loader holds the dead socket; never let it touch new keys
                reloader = None
            async with websockets.connect(WS_URL, ping_interval=20, max_size=2 ** 22) as ws:
                for i, t in enumerate(targets):
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": i + 1, "method": "logsSubscribe",
                                              "params": [{"mentions": [t]}, {"commitment": "processed"}]}))
                if a.wait_buys:
                    await BW.warm()
                reloader = asyncio.ensure_future(reload_keys(a, keys, targets, ws)) if (a.keys_file and not a.test_live) else None
                log("websocket connected, waiting for a launch… (Ctrl+C to stop)")
                async for msg in ws:
                    m = json.loads(msg)
                    v = (((m.get("params") or {}).get("result") or {}).get("value")) or {}
                    if not v or v.get("err"):
                        continue
                    logs = v.get("logs") or []
                    if not any("Instruction: Create" in l for l in logs):
                        continue
                    ev = create_from_logs(logs)
                    if not ev:
                        continue
                    user = ev.get("user")
                    if a.test_live:
                        if ev.get("quote_mint") not in (None, s.WSOL, SYSTEM) or user in done:
                            continue
                    elif user not in keys:
                        continue
                    mint = ev["mint"]
                    if mint in done:
                        continue
                    done.add(mint); done.add(user)
                    t_seen = time.time()
                    create_slot = (((m.get("params") or {}).get("result") or {}).get("context") or {}).get("slot")
                    log(f"LAUNCH ${ev.get('symbol')} {ev.get('name')!r} mint {mint} by {user[:6]}…  slot {create_slot}  sig {v.get('signature', '')[:10]}…")
                    if ev.get("quote_mint") not in (None, s.WSOL, SYSTEM):
                        log(f"   paired to {ev['quote_mint'][:6]}… (not SOL): this script only sells SOL pairs - sell manually")
                        continue
                    row = await handle_launch(a, keys, live, ev, events_from_logs(logs), create_slot, t_seen)
                    row["since_seen"] = round(time.time() - t_seen, 2); row["t"] = t_seen
                    record(row)
                    log(f"   done {row['since_seen']}s after seeing the create")
                    if a.test_live:
                        remaining -= 1
                        if remaining <= 0:
                            return
                    elif live and all(k in done for k in keys) and not a.keep_watching and not a.keys_file:
                        log("every watched wallet has launched and sold.")
                        return
        except (websockets.ConnectionClosed, OSError) as e:
            if reloader:
                reloader.cancel(); reloader = None
            log(f"websocket dropped ({e}); reconnecting")
            await asyncio.sleep(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m autosell", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--delay", type=float, default=2.0, help="seconds after the create is seen (default 2)")
    ap.add_argument("--slippage", type=float, default=30, help="%% below quote accepted on try 1 (try 2 takes anything)")
    ap.add_argument("--cu-price", type=int, default=1_000_000, help="priority fee micro-lamports/CU (1M ≈ 0.00015 SOL)")
    ap.add_argument("--dry", action="store_true", help="simulate the sell, never send")
    ap.add_argument("--test-live", type=int, metavar="N", help="no keys: simulate dev sells on N random live launches")
    ap.add_argument("--keys-file", help="file with one base58 key per line (instead of the prompt)")
    ap.add_argument("--wait-buys", action="store_true", help="fire on the first outside buy >= --min-buy (or at --delay, whichever first)")
    ap.add_argument("--min-buy", type=float, default=0.1, help="outside buy size (SOL) that triggers the sell with --wait-buys")
    ap.add_argument("--keep-watching", action="store_true", help="don't exit after every wallet has sold")
    a = ap.parse_args()
    a._dev_vsol = 0
    global BH
    BH = Blockhash()

    if config.RPC_IS_PUBLIC:
        log("using the public RPC endpoint (slower, may rate-limit); set LAUNCHER_RPC_URL / LAUNCHER_WS_URL for a faster one")
    load_buyback()

    def _refresh_buyback() -> None:   # pump rotates its protocol fee recipients: keep the list fresh
        while True:
            time.sleep(60)
            old = list(BUYBACK)
            try:
                load_buyback()
            except Exception:
                continue
            if set(old) != set(BUYBACK):
                log(f"pump fee recipients changed: now {len(BUYBACK)} ({', '.join(b[:6] for b in BUYBACK)})")
    threading.Thread(target=_refresh_buyback, daemon=True).start()
    keys: dict[str, Keypair] = {}
    if not a.test_live:
        keys = read_keys(a)
        if not keys and not a.keys_file:
            sys.exit("no keys given")
        if not keys:
            log("keys file has no valid keys yet: waiting, new keys arm within 1s of saving")
        for pub in keys:
            bal = rpc.call("getBalance", [pub])["value"]
            log(f"watching {pub}  balance {bal / 1e9:.4f} SOL")
    try:
        asyncio.run(watch(a, keys))
    except KeyboardInterrupt:
        log("stopped")


if __name__ == "__main__":
    main()
