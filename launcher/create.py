"""create.py: the one create flow shared by the CLI and the local UI.

  build_and_simulate()  build the full transaction and run simulateTransaction. Read-only, needs
                        no private key, sends nothing. This is the whole of --dry-run.
  launch()              simulate again, then sign and send. Only called after an explicit
                        confirmation (typed ticker on the CLI, typed LAUNCH + page token in the UI).

By construction a launch is: one coin, one dev wallet, an optional dev buy in the same transaction.
There is no code path here that adds other wallets, bundles, tips or follow-up trades.
"""
from __future__ import annotations

import json
import os
import time

from solders.keypair import Keypair

from . import config, grind, wallets
from . import pumptx as T

DEFAULT_PRIORITY_SOL = 0.0001
DEFAULT_CU_LIMIT = 300_000
# Shown before every create (CLI + local UI). pump.fun's block0 fee applies to buys from wallets other
# than the dev wallet in the creation block. This launcher only ever buys from the dev wallet, inside
# the create transaction itself, so there is nothing here that the fee applies to.
BLOCK0_NOTICE = ("Buying from other wallets in the creation block pays pump's block0 fee from Dec 4. "
                 "Buy from your dev wallet, transparently.")
PLACEHOLDER_URI ="https://ipfs.io/ipfs/bafkreiplaceholderplaceholderplaceholderplaceholder00"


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


def check_dev_buy(dev_buy_sol: float) -> float:
    dev_buy_sol = float(dev_buy_sol or 0)
    if dev_buy_sol < 0 or dev_buy_sol > config.MAX_DEV_BUY:
        raise ValueError(f"dev buy must be 0..{config.MAX_DEV_BUY} SOL (LAUNCHER_MAX_DEV_BUY)")
    return dev_buy_sol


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


def build_offline(variant: dict, user: str | None = None, uri: str | None = None,
                  priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int = DEFAULT_CU_LIMIT) -> dict:
    """Build (never sign, never send) with zero network calls. No dev buy: quoting one needs chain state."""
    v, warn = validate(variant)
    user = user or str(Keypair().pubkey())
    tx, info = T.build(user, Keypair(), v["name"], v["ticker"], uri or PLACEHOLDER_URI, 0.0, priority_sol,
                       cu_limit, blockhash=T.OFFLINE_BLOCKHASH)
    info.update(ok=None, offline=True, wallet=user, warnings=warn + ["offline build: not simulated"],
                metadata_uri=uri or PLACEHOLDER_URI)
    return {"tx": tx, "info": info, "v": v}


def build_and_simulate(variant: dict, user: str, mint_kp: Keypair, uri: str, dev_buy_sol: float = 0.0,
                       priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int = DEFAULT_CU_LIMIT) -> dict:
    v, warn = validate(variant)
    dev_buy = check_dev_buy(dev_buy_sol)
    bal = T.balance(user)
    payer, proxied = user, False
    # Estimate need: rent ~0.006 + buy*1.03 + fees. If the dev wallet can't cover it, simulate with a
    # funded PROXY payer purely to validate the transaction (nothing is ever sent from here).
    need = 0.0065 + dev_buy * 1.03 + priority_sol + 0.00001
    fee_cfg = T.fees.settings()
    need += fee_cfg["lamports"] / 1e9
    if bal / 1e9 < need:
        payer, proxied = proxy_payer(int(need * 1e9)), True
    tx, info = T.build(payer, mint_kp, v["name"], v["ticker"], uri, dev_buy, priority_sol, cu_limit)
    pre = T.balance(payer)
    r = T.simulate(tx, [payer])
    post = (r["post_lamports"] or [None])[0]
    cost = (pre - post) / 1e9 if (r["ok"] and post is not None) else None
    info.update(ok=r["ok"], err=r["err"], logs=r["logs"], units=r["units"], wallet=user,
                wallet_sol=bal / 1e9, simulated_payer="proxy (dev wallet unfunded)" if proxied else "dev wallet",
                est_cost_sol=cost, est_need_sol=round((cost or need) + 0.0005, 6),
                warnings=warn, metadata_uri=uri)
    if proxied:
        info["warnings"].append(f"dev wallet has {bal / 1e9:.4f} SOL; fund ~{info['est_need_sol']:.4f} SOL before launching")
    return {"tx": tx, "info": info, "v": v}


def record(row: dict) -> None:
    config.data_dir()
    with open(config.LAUNCH_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def launched_wallets() -> dict[str, dict]:
    """pubkey -> launch row, for wallets that already launched from this install."""
    out: dict[str, dict] = {}
    if os.path.exists(config.LAUNCH_LOG):
        with open(config.LAUNCH_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("ok") and r.get("event") == "launch":
                    out[r["wallet"]] = r
    return out


def launch(variant: dict, wallet_id: int, uri: str, dev_buy_sol: float = 0.0,
           priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int = DEFAULT_CU_LIMIT,
           use_vanity: bool = True, allow_reuse: bool = False, on_success=None) -> dict:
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
    try:
        res = build_and_simulate(variant, w["pubkey"], mint_kp, uri, dev_buy_sol, priority_sol, cu_limit)
        info, v = res["info"], res["v"]
        if info["simulated_payer"] != "dev wallet":
            raise ValueError(f"dev wallet underfunded: has {info['wallet_sol']:.4f} SOL, needs ~{info['est_need_sol']:.4f}")
        if not info["ok"]:
            raise ValueError(f"pre-send simulation failed: {info['err']}")
        user_kp = wallets.keypair(wallet_id)
        tx, _ = T.build(w["pubkey"], mint_kp, v["name"], v["ticker"], uri, check_dev_buy(dev_buy_sol),
                        priority_sol, cu_limit, user_kp=user_kp)
        ok, sig, e = T.send_and_confirm(tx)
    except Exception:
        if vanity:  # an unused vanity mint goes back to the pool unless the create actually landed
            try:
                st = T.rpc.call("getAccountInfo", [str(mint_kp.pubkey()), {"encoding": "base64"}])
                if not (st or {}).get("value"):
                    grind.push_back(mint_kp)
            except Exception:  # noqa: BLE001
                pass
        raise
    mint = str(mint_kp.pubkey())
    row = {"t": time.time(), "event": "launch", "ok": ok, "sig": sig, "error": e, "wallet": w["pubkey"],
           "wallet_id": wallet_id, "mint": mint, "vanity": vanity, "name": v["name"], "ticker": v["ticker"],
           "uri": uri, "dev_buy_sol": float(dev_buy_sol or 0), "fee_hook": info.get("fee_hook")}
    record(row)
    if not ok and vanity:
        grind.push_back(mint_kp)
    if ok and on_success is not None:
        on_success(user_kp, row)  # e.g. the optional autosell; the keypair stays inside this process
    return {**row, "pump_url": f"https://pump.fun/coin/{mint}", "solscan": f"https://solscan.io/tx/{sig}"}
