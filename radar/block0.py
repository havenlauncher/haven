"""block0: who bought in the same slot the coin was created in, other than the creator.

pump.fun has announced a "block0 fee" starting 2026-12-04: a buy from any wallet other than the
dev wallet, landing in the block (slot) the coin is created in, pays an extra fee. Dev wallet buys
in that block are not charged. The rate has not been published, so it is a config value here:

  BLOCK0_FEE_BPS   unset (default) -> reports "rate TBA", no estimate
                   e.g. 50         -> 0.50 %, and an estimated fee is reported

This module is pure: it takes already-fetched transaction summaries and returns a dict. It makes
no network calls, never signs and needs no keys.

The fee estimate is `rate x SOL spent by non-dev buys in the creation slot`. pump.fun has not
published the exact base the fee is charged on, so treat the number as an estimate only.
"""
from __future__ import annotations

import datetime as _dt

from launcher import config

FEE_START_DATE = "2026-12-04"   # announced start (UTC date; the exact time was not announced)
TOKEN_DECIMALS = 6
DEFAULT_TOTAL_SUPPLY = 10 ** 15  # 1e9 tokens, 6 decimals (CreateEvent.token_total_supply)
RATE_TBA = "rate TBA"


def fee_bps() -> int | None:
    """BLOCK0_FEE_BPS from the environment / .env. None when unset. Raises ValueError when invalid."""
    raw = config.env("BLOCK0_FEE_BPS").strip()
    if not raw:
        return None
    try:
        bps = int(raw)
    except ValueError:
        raise ValueError(f"BLOCK0_FEE_BPS must be a whole number of basis points, got {raw!r}") from None
    if not 0 <= bps <= 10_000:
        raise ValueError("BLOCK0_FEE_BPS must be 0..10000")
    return bps


def rate_label(bps: int | None) -> str:
    return RATE_TBA if bps is None else f"{bps / 100:.2f}%"


def fee_in_effect(created_at: float | None) -> bool | None:
    """True if the coin was created on or after the announced start date (UTC). None if unknown."""
    if created_at is None:
        return None
    start = _dt.datetime.strptime(FEE_START_DATE, "%Y-%m-%d").replace(tzinfo=_dt.timezone.utc)
    return created_at >= start.timestamp()


def analyze(dev: str, slot0: int, txs: list[dict], *, bps: int | None = None, created_at: float | None = None,
            total_supply: int | None = None, complete: bool = True) -> dict:
    """Block0 summary for one coin.

    dev         creator wallet (exempt from the fee)
    slot0       slot of the create transaction
    txs         successful transactions touching the coin's curve, each
                {"sig": str, "slot": int, "signers": [pubkey, ...],
                 "trades": [{"user": pubkey, "is_buy": bool, "sol_amount": lamports, "token_amount": base units}]}
                Transactions in other slots are ignored.
    bps         fee rate in basis points, or None when not announced
    created_at  unix time of the create (only used for `fee_in_effect`)
    complete    False if the caller could not fetch every transaction in the creation slot
    """
    supply = int(total_supply or DEFAULT_TOTAL_SUPPLY)
    wallets: dict[str, dict] = {}
    outside_txs = 0
    dev_lamports = dev_tokens = 0
    for tx in txs:
        if tx.get("slot") != slot0:
            continue
        signers = set(tx.get("signers") or [])
        buys = [t for t in tx.get("trades") or [] if t.get("is_buy")]
        outside = [t for t in buys if t["user"] != dev]
        for t in buys:
            if t["user"] == dev:
                dev_lamports += int(t["sol_amount"])
                dev_tokens += int(t.get("token_amount") or 0)
        if not outside:
            continue
        outside_txs += 1
        for t in outside:
            w = wallets.setdefault(t["user"], {"wallet": t["user"], "buys": 0, "lamports": 0, "tokens": 0,
                                               "cosigned_with_dev": False})
            w["buys"] += 1
            w["lamports"] += int(t["sol_amount"])
            w["tokens"] += int(t.get("token_amount") or 0)
            if dev in signers:   # the dev wallet signed the transaction that carried this wallet's buy
                w["cosigned_with_dev"] = True

    def pct(tokens: int) -> float:
        return round(100 * tokens / supply, 4) if supply else 0.0

    rows = sorted(({"wallet": w["wallet"], "buys": w["buys"], "sol": round(w["lamports"] / 1e9, 9),
                    "tokens": w["tokens"] / 10 ** TOKEN_DECIMALS, "pct_supply": pct(w["tokens"]),
                    "cosigned_with_dev": w["cosigned_with_dev"]} for w in wallets.values()),
                  key=lambda r: (-r["sol"], r["wallet"]))
    lamports = sum(w["lamports"] for w in wallets.values())
    tokens = sum(w["tokens"] for w in wallets.values())
    est = None if bps is None else round(lamports * bps / 10_000 / 1e9, 9)
    return {
        "slot": slot0,
        "complete": bool(complete),
        "wallets": rows,
        "outside_wallets": len(rows),
        "outside_buy_txs": outside_txs,
        "outside_sol": round(lamports / 1e9, 9),
        "outside_pct_supply": pct(tokens),
        "dev_buy_sol": round(dev_lamports / 1e9, 9),
        "dev_pct_supply": pct(dev_tokens),
        "cosigned_with_dev": any(r["cosigned_with_dev"] for r in rows),
        "cosigned_wallets": sum(1 for r in rows if r["cosigned_with_dev"]),
        "block0_fee_exposed": bool(rows),
        "fee_bps": bps,
        "fee_rate": rate_label(bps),
        "fee_in_effect": fee_in_effect(created_at),
        "est_fee_sol": est,
    }


def reprice(b: dict | None, bps: int | None) -> dict | None:
    """A logged block0 dict re-estimated at `bps` (rows logged before the rate was known say "rate TBA")."""
    if not b or bps is None:
        return b
    return {**b, "fee_bps": bps, "fee_rate": rate_label(bps), "est_fee_sol": round(b["outside_sol"] * bps / 10_000, 9)}


def summary(b: dict | None) -> str:
    """One line for the CLI."""
    if not b:
        return "block0: n/a"
    if not b["block0_fee_exposed"]:
        s = "block0: no non-dev buys in the creation slot"
    else:
        s = (f"block0: {b['outside_wallets']} non-dev wallet{'s' if b['outside_wallets'] != 1 else ''} bought "
             f"{b['outside_sol']:.3f} SOL / {b['outside_pct_supply']:.2f}% supply"
             f"{' · co-signed with dev' if b['cosigned_with_dev'] else ''} · fee-exposed ({b['fee_rate']}"
             + (f", est. {b['est_fee_sol']:.4f} SOL" if b["est_fee_sol"] is not None else "") + ")")
        if b.get("fee_in_effect") is False:
            s += f" · before {FEE_START_DATE}, fee not yet in effect"
    return s + ("" if b["complete"] else " · partial data")
