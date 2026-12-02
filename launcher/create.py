"""create.py: the one create flow shared by the CLI and the local UI.

  build_and_simulate()  build the full transaction and run simulateTransaction. Read-only, needs
                        no private key, sends nothing. This is the whole of --dry-run.
  launch()              simulate again, then sign and send. Only called after an explicit
                        confirmation (typed ticker on the CLI, typed LAUNCH + page token in the UI).

By construction a launch is: one coin, one dev wallet, an optional dev buy in the same transaction.
There is no code path here that adds other wallets, bundles, tips or follow-up trades.

The pair (SOL, USDC, a listed mint, another pump coin) and pump's own create options (mayhem mode,
holder rewards, creator fee rate on custom pairs, a separate creator address) are chosen through
`opts`; see make_opts() and launcher/quotes.py.
"""
from __future__ import annotations

import json
import os
import time

from solders.keypair import Keypair

from . import config, grind, wallets
from . import pumptx as T
from . import quotes as Q

DEFAULT_PRIORITY_SOL = 0.0001
DEFAULT_CU_LIMIT = 300_000          # SOL pair: create + dev buy uses ~215k
DEFAULT_CU_LIMIT_QUOTE = 600_000    # other pairs: real creates on a migrated pump-coin pair use ~385k
# Shown before every create (CLI + local UI). pump.fun's block0 fee applies to buys from wallets other
# than the dev wallet in the creation block. This launcher only ever buys from the dev wallet, inside
# the create transaction itself, so there is nothing here that the fee applies to.
BLOCK0_NOTICE = ("Buying from other wallets in the creation block pays pump's block0 fee from Dec 4. "
                 "Buy from your dev wallet, transparently.")
PLACEHOLDER_URI ="https://ipfs.io/ipfs/bafkreiplaceholderplaceholderplaceholderplaceholder00"
OPT_KEYS = ("quote", "creator", "mayhem", "cashback", "creator_fee_bps", "holder_reward")


def validate(v: dict) -> tuple[dict, list[str]]:
    """Normalise {name, ticker, ...}. Returns (variant, warnings); raises ValueError on bad input."""
    v = dict(v or {})
    v["name"] = (v.get("name") or "").strip()
    v["ticker"] = (v.get("ticker") or "").strip().lstrip("$")
    warn: list[str] = []
    if not v["name"] or not v["ticker"]:
        raise ValueError("name and ticker required")
    if len(v["name"].encode()) > 32:
        raise ValueError("name > 32 bytes")
    if len(v["ticker"].encode()) > 13:
        raise ValueError("ticker > 13 bytes")
    if len(v["ticker"]) > 10:
        warn.append("ticker > 10 chars: pump.fun's own form caps at 10; the on-chain create still accepts it (see sim)")
    return v, warn


def check_dev_buy(dev_buy_sol: float, quote: Q.Quote | None = None) -> float:
    """SOL pair: 0..LAUNCHER_MAX_DEV_BUY SOL. Other pairs: the same cap as a share of supply (see build_and_simulate)."""
    dev_buy_sol = float(dev_buy_sol or 0)
    if dev_buy_sol < 0:
        raise ValueError("dev buy cannot be negative")
    if (quote is None or quote.is_sol) and dev_buy_sol > config.MAX_DEV_BUY:
        raise ValueError(f"dev buy must be 0..{config.MAX_DEV_BUY} SOL (LAUNCHER_MAX_DEV_BUY)")
    return dev_buy_sol


def _flag(x) -> bool:
    return x is True or str(x).strip().lower() in ("1", "true", "yes", "on")


def make_opts(raw: dict | None, offline: bool = False) -> tuple[T.CreateOpts, list[str]]:
    """Turn user input into CreateOpts. Raises ValueError on input that can never be valid; rules that
    pump.fun can switch on and off are returned as warnings and left for the simulation to settle."""
    raw = raw or {}
    warn: list[str] = []
    spec = (raw.get("quote") or "").strip()
    is_sol = not spec or spec.upper() in ("SOL", "WSOL") or spec in (T.s.WSOL, Q.DEFAULT_PK)
    if offline and not is_sol:
        raise ValueError("--offline cannot resolve a non-SOL pair (the pair's accounts are read from chain): use --dry-run")
    g = {} if offline else T.global_state()
    quote = Q.SOL if is_sol else Q.resolve(spec, T.rpc, g)
    creator = (raw.get("creator") or "").strip() or None
    if creator is not None:
        if not T.s.is_valid_pubkey(creator) or creator == Q.DEFAULT_PK:
            raise ValueError("--creator must be a valid Solana address (and not the all-zero address)")
        warn.append(f"creator fees for this coin accrue to {creator}, not to the dev wallet. Claiming is "
                    "permissionless and always pays that address")
    fee_bps = int(raw.get("creator_fee_bps") or 0)
    if fee_bps < 0 or fee_bps > 10_000:
        raise ValueError("creator fee must be 0..10000 bps")
    o = T.CreateOpts(quote=quote, creator=creator, mayhem=_flag(raw.get("mayhem")), cashback=_flag(raw.get("cashback")),
                     creator_fee_bps=fee_bps, holder_reward=_flag(raw.get("holder_reward")))
    if fee_bps:
        if not quote.custom_pair:
            warn.append("creator fee rate is only settable on custom pairs; on SOL and USDC pairs pump.fun ignores "
                        "it and applies the standard schedule")
        mx = g.get("max_configurable_creator_fee_bps")
        if mx is not None and fee_bps > int(mx):
            raise ValueError(f"creator fee {fee_bps} bps is above pump.fun's current maximum of {int(mx)} bps "
                             "(CreatorFeeBpsOutOfRange)")
        if g and not g.get("creator_fee_configurable", True):
            warn.append("pump.fun currently has configurable creator fees switched off (CreatorFeeNotConfigurable)")
    if o.cashback:
        warn.append("cashback is deprecated by pump.fun: create_v2 rejects it (CashbackDeprecated). Existing "
                    "cashback coins keep accruing and can still be claimed (`fees claim-cashback`)")
    if o.mayhem:
        warn.append("mayhem mode: pump.fun mints extra supply to its mayhem agent, which trades the coin for the "
                    "first 24h. It cannot be switched off after the create")
        if quote.custom_pair:
            warn.append("mayhem mode only works on SOL and USDC pairs (MayhemModeQuoteMintNotAllowed)")
        if g and not g.get("mayhem_mode_enabled", True):
            warn.append("pump.fun currently has mayhem mode switched off (MayhemModeDisabled)")
    if o.holder_reward:
        warn.append("holder rewards: the creator fee of every trade goes to holders, there is nothing for the "
                    "creator to claim, and it is permanent")
        if g and not g.get("is_holder_reward_enabled", True):
            warn.append("pump.fun currently has holder-rewards creates switched off (HolderRewardDisabled)")
    warn += [f"pair: {n}" for n in quote.notes]
    return o, warn


def explain_err(err) -> str | None:
    """{'InstructionError': [i, {'Custom': 6071}]} -> 'ix 0: MayhemModeQuoteMintNotAllowed (6071) ...'."""
    try:
        idx, detail = err["InstructionError"]
        code = detail["Custom"]
    except (TypeError, KeyError, ValueError):
        return None
    for e in _idl_errors():
        if e["code"] == code:
            return f"ix {idx}: {e['name']} ({code}): {e.get('msg', '')}"
    return f"ix {idx}: custom error {code}"


_ERRS: list[dict] = []


def _idl_errors() -> list[dict]:
    if not _ERRS:
        with open(os.path.join(T.s.HERE, "idl", "pump.json"), encoding="utf-8") as f:
            _ERRS.extend(json.load(f).get("errors", []))
    return _ERRS


_PROXY_KEYS = ("withdraw_authority", "holder_reward_claim_authority", "admin_set_creator_authority", "authority")


def proxy_payer(need_lamports: int) -> str:
    """A funded public account used ONLY as the simulated fee payer when the dev wallet is unfunded.

    Simulation does not verify signatures and broadcasts nothing, so any funded system account
    works; a proxied simulation can never be sent (nobody here holds that account's key). Default:
    the first of pump's own authority accounts (read from the on-chain Global config) that is a
    plain system account with enough SOL. Override with LAUNCHER_SIM_PROXY=<any funded address>.
    """
    override = config.env("LAUNCHER_SIM_PROXY")
    if override:
        return override
    g = T.global_state()
    cands = [g[k] for k in _PROXY_KEYS if g.get(k)]
    for addr, acc in zip(cands, T.rpc.accounts(cands)):
        if acc and acc["owner"] == T.SYSTEM and not acc["data"] and acc["lamports"] >= need_lamports + 10_000_000:
            return addr
    raise ValueError("no funded proxy payer found for the simulation: fund the dev wallet, or set "
                     "LAUNCHER_SIM_PROXY to any funded public address")


def token_balance(owner: str, mint: str, prog: str) -> int:
    """Raw balance of owner's associated token account for mint (0 if it does not exist)."""
    acc = T.rpc.account(T.ata(owner, mint, prog))
    if not acc or len(acc["data"]) < 72:
        return 0
    return int.from_bytes(acc["data"][64:72], "little")


def _recent_holders(quote: Q.Quote, need_units: int, scan: int = 12) -> list[str]:
    """Owners seen holding >= need_units of the quote in recent transactions that touch the mint."""
    out: list[str] = []
    sigs = T.rpc.call("getSignaturesForAddress", [quote.mint, {"limit": 40}]) or []
    for sg in [x for x in sigs if not x.get("err")][:scan]:
        tx = T.rpc.tx(sg["signature"])
        for tb in ((tx or {}).get("meta") or {}).get("postTokenBalances") or []:
            if tb.get("mint") == quote.mint and int(tb["uiTokenAmount"]["amount"]) >= need_units and tb.get("owner"):
                if tb["owner"] not in out:
                    out.append(tb["owner"])
        if len(out) >= 12:
            break
    return out


def quote_proxy_payer(quote: Q.Quote, need_units: int, need_lamports: int) -> str:
    """A public account that holds enough of the quote token AND enough SOL, used ONLY as the simulated
    payer for a dry run of a dev buy in the quote asset. Looked up among the mint's largest holders,
    or (when the endpoint refuses that call, as the public one does) among recent holders."""
    override = config.env("LAUNCHER_SIM_PROXY")
    if override:
        return override
    owners: list[str] = []
    try:
        top = T.rpc.call("getTokenLargestAccounts", [quote.mint, {"commitment": "confirmed"}], retries=2)["value"]
        tas = [t["address"] for t in top if int(t.get("amount") or 0) >= need_units]
        for acc in T.rpc.accounts(tas):
            if acc and len(acc["data"]) >= 64:
                owners.append(str(T.s.Pubkey.from_bytes(acc["data"][32:64])))
    except Exception:  # noqa: BLE001
        owners = _recent_holders(quote, need_units)
    owners = [o for o in dict.fromkeys(owners) if T.s.is_valid_pubkey(o)]
    atas = [T.ata(o, quote.mint, quote.token_program) for o in owners]
    accs = T.rpc.accounts(owners + atas)
    for i, owner in enumerate(owners):
        acc, ta = accs[i], accs[len(owners) + i]
        if (acc and acc["owner"] == T.SYSTEM and not acc["data"] and acc["lamports"] >= need_lamports + 10_000_000
                and ta and len(ta["data"]) >= 72 and int.from_bytes(ta["data"][64:72], "little") >= need_units):
            return owner
    raise ValueError(f"no public {quote.symbol} holder with enough SOL found to stand in for the simulation: hold "
                     f"the quote token in the dev wallet, or set LAUNCHER_SIM_PROXY to an address that does")


def _buyback_plan(quote: Q.Quote) -> tuple[str, list[tuple[str, str, str]]]:
    """buy_*_v2 never creates the buyback recipient's quote token account. Pick a recipient that has
    one; if none does (a brand-new quote coin), create it idempotently in the same transaction."""
    _, bbs = T.fee_recipients()
    atas = [T.ata(b, quote.mint, quote.token_program) for b in bbs]
    for b, acc in zip(bbs, T.rpc.accounts(atas)):
        if acc:
            return b, []
    return bbs[0], [(bbs[0], quote.mint, quote.token_program)]


def build_offline(variant: dict, user: str | None = None, uri: str | None = None,
                  priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int | None = None,
                  opts: dict | None = None) -> dict:
    """Build (never sign, never send) with zero network calls. No dev buy and SOL pair only: both need chain state."""
    v, warn = validate(variant)
    o, ow = make_opts(opts, offline=True)
    user = user or str(Keypair().pubkey())
    tx, info = T.build(user, Keypair(), v["name"], v["ticker"], uri or PLACEHOLDER_URI, 0.0, priority_sol,
                       cu_limit or DEFAULT_CU_LIMIT, blockhash=T.OFFLINE_BLOCKHASH, opts=o)
    info.update(ok=None, offline=True, wallet=user, warnings=warn + ow + ["offline build: not simulated"],
                metadata_uri=uri or PLACEHOLDER_URI)
    return {"tx": tx, "info": info, "v": v}


def _event(events: list[dict], name: str) -> dict | None:
    return next((e for e in events if e.get("event") == name), None)


def build_and_simulate(variant: dict, user: str, mint_kp: Keypair, uri: str, dev_buy_sol: float = 0.0,
                       priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int | None = None,
                       opts: dict | None = None) -> dict:
    v, warn = validate(variant)
    o, ow = make_opts(opts)
    warn += ow
    q = o.quote
    dev_buy = check_dev_buy(dev_buy_sol, q)
    cu_limit = int(cu_limit or (DEFAULT_CU_LIMIT if q.is_sol else DEFAULT_CU_LIMIT_QUOTE))
    bal = T.balance(user)
    payer, proxied = user, False
    # Estimate need: rent ~0.006 (+ token accounts on a non-SOL pair) + SOL buy*1.03 + fees. If the dev
    # wallet can't cover it, simulate with a funded PROXY payer purely to validate the transaction
    # (nothing is ever sent from here).
    need = 0.0065 + (dev_buy * 1.03 if q.is_sol else 0.0) + priority_sol + 0.00001
    if not q.is_sol:
        need += 0.0021 * (1 + (6 if dev_buy else 0))  # the curve's quote account; fee/vault/user accounts on a buy
    fee_cfg = T.fees.settings()
    need += fee_cfg["lamports"] / 1e9
    spend_units = q.units(dev_buy) if (dev_buy and not q.is_sol) else 0
    quote_bal = token_balance(user, q.mint, q.token_program) if spend_units else 0
    short_sol, short_quote = bal / 1e9 < need, quote_bal < spend_units
    if short_quote:
        payer, proxied = quote_proxy_payer(q, spend_units, int(need * 1e9)), True
    elif short_sol:
        payer, proxied = proxy_payer(int(need * 1e9)), True

    # A dev buy needs two facts only the program knows before the coin exists: the starting reserves
    # on a pump-coin pair, and the creator address it records on a holder-rewards coin. Read both from
    # a create-only simulation of this exact mint (read-only), then build the real transaction.
    probe: dict = {}
    extra_atas: list[tuple[str, str, str]] = []
    if dev_buy and (q.source == "pump-coin" or o.holder_reward):
        ptx, _ = T.build(payer, mint_kp, v["name"], v["ticker"], uri, 0.0, priority_sol, cu_limit, opts=o)
        pr = T.simulate(ptx, [payer])
        ce = _event(pr["events"], "CreateEvent")
        if not pr["ok"] or not ce:
            info = {"ok": False, "err": pr["err"], "err_name": explain_err(pr["err"]), "logs": pr["logs"],
                    "units": pr["units"], "wallet": user, "wallet_sol": bal / 1e9, "mint": str(mint_kp.pubkey()),
                    "simulated_payer": "proxy (dev wallet unfunded)" if proxied else "dev wallet",
                    "instructions": ["pump.create_v2 (create-only probe)"], "tx_version": 1,
                    "tx_bytes": len(bytes(ptx)), "cu_limit": cu_limit, "fee_hook": fee_cfg, "pair": q.public(),
                    "options": o.public(), "est_cost_sol": None, "est_need_sol": round(need, 6), "metadata_uri": uri,
                    "priority_fee_sol": priority_sol, "base_fee_sol": 5000 * ptx.n_sig / 1e9,
                    "warnings": warn + ["the create-only probe failed, so the dev buy was not built"]}
            return {"tx": ptx, "info": info, "v": v, "build": None}
        probe = {"creator": ce["creator"], "virtual_quote_reserves": ce.get("virtual_quote_reserves")}
    if spend_units:
        probe["buyback_recipient"], extra_atas = _buyback_plan(q)
        vqr = probe.get("virtual_quote_reserves") or q.initial_virtual_quote_reserves
        pct = T.quote_buy_estimate(spend_units, vqr, o.creator_fee_bps if q.custom_pair else 0)["pct_supply"]
        cap = T.max_dev_buy_pct()
        if pct > cap:
            raise ValueError(f"dev buy of {dev_buy} {q.symbol} is about {pct:.2f}% of supply; the cap is {cap:.2f}% "
                             f"(what LAUNCHER_MAX_DEV_BUY={config.MAX_DEV_BUY} SOL buys on a SOL pair)")

    tx, info = T.build(payer, mint_kp, v["name"], v["ticker"], uri, dev_buy, priority_sol, cu_limit, opts=o,
                       probe=probe, extra_atas=extra_atas)
    pre = T.balance(payer)
    r = T.simulate(tx, [payer])
    post = (r["post_lamports"] or [None])[0]
    cost = (pre - post) / 1e9 if (r["ok"] and post is not None) else None
    info.update(ok=r["ok"], err=r["err"], err_name=explain_err(r["err"]), logs=r["logs"], units=r["units"],
                wallet=user, wallet_sol=bal / 1e9,
                simulated_payer="proxy (dev wallet unfunded)" if proxied else "dev wallet",
                est_cost_sol=cost, est_need_sol=round((cost or need) + 0.0005, 6),
                warnings=warn, metadata_uri=uri)
    ce, te = _event(r["events"], "CreateEvent"), _event(r["events"], "TradeEvent")
    if ce:
        info["sim_create"] = {k: ce.get(k) for k in ("creator", "quote_mint", "virtual_quote_reserves", "depth",
                                                     "creator_fee_bps", "is_holder_reward", "is_mayhem_mode",
                                                     "is_cashback_enabled", "token_total_supply")}
    if te and info.get("dev_buy"):
        info["dev_buy"]["sim_tokens"] = te.get("token_amount")
        info["dev_buy"]["sim_ui_tokens"] = (te.get("token_amount") or 0) / 1e6
        info["dev_buy"]["sim_quote_spent"] = te.get("quote_amount") if not q.is_sol else te.get("sol_amount")
    if spend_units:
        info["dev_buy"]["wallet_quote"] = q.ui(quote_bal)
        if short_quote:
            info["warnings"].append(f"dev wallet holds {q.ui(quote_bal):g} {q.symbol}; the dev buy needs {dev_buy:g}. "
                                    f"This launcher does not swap for you: fund the wallet with {q.symbol} first")
    if proxied and short_sol:
        info["warnings"].append(f"dev wallet has {bal / 1e9:.4f} SOL; fund ~{info['est_need_sol']:.4f} SOL before launching")
    return {"tx": tx, "info": info, "v": v, "build": {"opts": o, "probe": probe, "extra_atas": extra_atas,
                                                      "cu_limit": cu_limit}}


def record(row: dict) -> None:
    config.data_dir()
    with open(config.LAUNCH_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
        f.flush()
        os.fsync(f.fileno())


STOPPED = "this program stopped before the result was known"


def log_rows() -> list[dict]:
    """The launch log, oldest first. A launch is written down twice: once just before it is sent
    (unconfirmed, `sending`), once with its result. The result replaces the first row in place; a
    first row with no result after it (the program was closed or crashed while waiting) stays
    unconfirmed, because the transaction may have landed."""
    rows: list[dict] = []
    at: dict[str, int] = {}
    if os.path.exists(config.LAUNCH_LOG):
        with open(config.LAUNCH_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                sig = r.get("sig") if r.get("event") == "launch" else None
                if sig and sig in at:
                    rows[at[sig]] = r
                    continue
                if sig:
                    at[sig] = len(rows)
                rows.append(r)
    return rows


def launched_wallets() -> dict[str, dict]:
    """pubkey -> launch row, for wallets that already launched from this install."""
    out: dict[str, dict] = {}
    for r in log_rows():
        if (r.get("ok") or r.get("unconfirmed")) and r.get("event") == "launch":  # unconfirmed may have landed
            out[r["wallet"]] = r
    return out


def mint_is_unused(ok: bool, error: str | None) -> bool:
    """May this vanity mint be used again? Only when the create is known to have failed on chain."""
    return not ok and not T.is_unconfirmed(error)


def result_row(w, wallet_id, mint_kp, vanity, v, uri, dev_buy_sol, info, b, *, ok, sig, e, sending=False) -> dict:
    row = {"t": time.time(), "event": "launch", "ok": ok, "sig": sig, "error": e, "unconfirmed": T.is_unconfirmed(e), "wallet": w["pubkey"],
           "wallet_id": wallet_id, "mint": str(mint_kp.pubkey()), "vanity": vanity, "name": v["name"], "ticker": v["ticker"],
           "uri": uri, "dev_buy_sol": float(dev_buy_sol or 0), "fee_hook": info.get("fee_hook"),
           "pair": b["opts"].quote.symbol, "quote_mint": b["opts"].quote.mint,
           "creator": b["opts"].creator or w["pubkey"], "options": b["opts"].public()}
    if sending:
        row["sending"] = True
    return row


def launch(variant: dict, wallet_id: int, uri: str, dev_buy_sol: float = 0.0,
           priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int | None = None,
           use_vanity: bool = True, allow_reuse: bool = False, on_success=None,
           opts: dict | None = None) -> dict:
    """SENDS A REAL TRANSACTION. Callers must have collected an explicit confirmation first.

    Order: checks -> build + simulate with the real dev wallet as payer -> (only if that passes)
    read the key, sign, send. The key is read as late as possible and never leaves this process.
    on_success(user_kp, row), if given, runs after a confirmed create (used by the optional autosell).
    """
    if not uri:
        raise ValueError("a metadataUri is required to launch")
    w = next((r for r in wallets.rows() if r["id"] == wallet_id), None)
    if not w:
        raise ValueError("unknown wallet id")
    if w["pubkey"] in launched_wallets() and not allow_reuse:
        raise ValueError("this wallet already launched a coin from this install; use a fresh wallet")
    mint_kp = grind.pop() if use_vanity else None
    vanity = mint_kp is not None
    mint_kp = mint_kp or Keypair()
    sending = False
    try:
        res = build_and_simulate(variant, w["pubkey"], mint_kp, uri, dev_buy_sol, priority_sol, cu_limit, opts=opts)
        info, v, b = res["info"], res["v"], res["build"]
        if info["simulated_payer"] != "dev wallet":
            raise ValueError(f"dev wallet underfunded: has {info['wallet_sol']:.4f} SOL, needs ~{info['est_need_sol']:.4f}"
                             + (" (and the pair's quote token for the dev buy)" if not b or not b["opts"].quote.is_sol else ""))
        if not info["ok"] or b is None:
            raise ValueError(f"pre-send simulation failed: {info.get('err_name') or info['err']}")
        user_kp = wallets.keypair(wallet_id)
        tx, _ = T.build(w["pubkey"], mint_kp, v["name"], v["ticker"], uri, check_dev_buy(dev_buy_sol, b["opts"].quote),
                        priority_sol, b["cu_limit"], user_kp=user_kp, opts=b["opts"], probe=b["probe"],
                        extra_atas=b["extra_atas"])
        # Written down BEFORE the bytes leave: if this program is closed while it waits, the wallet
        # still counts as used and the mint stays out of the pool. No record, no send.
        sending = True
        record(result_row(w, wallet_id, mint_kp, vanity, v, uri, dev_buy_sol, info, b,
                          ok=False, sig=tx.signature, e=T.unconfirmed(tx.signature, STOPPED), sending=True))
        ok, sig, e = T.send_and_confirm(tx)
    except Exception:
        # an unused vanity mint goes back to the pool unless it was handed to the send (it may land)
        if vanity and not sending:
            try:
                st = T.rpc.call("getAccountInfo", [str(mint_kp.pubkey()), {"encoding": "base64"}])
                if not (st or {}).get("value"):
                    grind.push_back(mint_kp)
            except Exception:  # noqa: BLE001
                pass
        raise
    row = result_row(w, wallet_id, mint_kp, vanity, v, uri, dev_buy_sol, info, b, ok=ok, sig=sig, e=e)
    record(row)
    if vanity and mint_is_unused(ok, e):
        grind.push_back(mint_kp)
    if ok and on_success is not None:
        on_success(user_kp, row)  # e.g. the optional autosell; the keypair stays inside this process
    return {**row, "pump_url": f"https://pump.fun/coin/{row['mint']}", "solscan": f"https://solscan.io/tx/{sig}"}
