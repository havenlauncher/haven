"""ops.py: the shared simulate-then-send path for everything that is not a create, plus wallet ops.

  plan()        wrap instructions into a transaction and simulate it. Read-only, no key needed.
  execute()     simulate with the real local wallet as payer and, only if that passes, sign and send.
                Callers must have collected a typed confirmation first (CLI prompt / UI token).

Wallet ops (all local wallets only, nothing automatic):
  balances()          SOL and token balances, read-only
  close_empty_plan()  close token accounts with a zero balance and get their rent back
  sweep_plan()        move SOL and/or tokens from one local wallet to an address the user typed

There is deliberately no "distribute to many wallets" here: funding is one plain transfer you make
yourself, and this project does not build hop or mixer funding.
"""
from __future__ import annotations

import struct
import time

from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from . import config, create, wallets
from . import feetools as F
from . import pumptx as T

P = Pubkey.from_string
DEFAULT_PRIORITY_SOL = 0.00002
BASE_FEE = 5000
CLOSE_PER_TX = 12
TOKENS_PER_TX = 4


def _ix(program: str, data: bytes, accts) -> Instruction:
    return Instruction(P(program), data, [AccountMeta(P(a), sg, w) for a, sg, w in accts])


def transfer_ix(src: str, dst: str, lamports: int) -> Instruction:
    return _ix(T.SYSTEM, struct.pack("<IQ", 2, lamports), [(src, True, True), (dst, False, True)])


def transfer_checked_ix(src_acct: str, mint: str, dst_acct: str, owner: str, amount: int, decimals: int,
                        prog: str) -> Instruction:
    return _ix(prog, bytes([12]) + struct.pack("<QB", amount, decimals),
               [(src_acct, False, True), (mint, False, False), (dst_acct, False, True), (owner, True, False)])


def harvest_withheld_ix(mint: str, accounts: list[str], prog: str = F.TOKEN22) -> Instruction:
    """Token-2022 TransferFee HarvestWithheldTokensToMint (permissionless): moves withheld transfer fees
    from token accounts to the mint, which is what lets an otherwise empty account be closed."""
    return _ix(prog, bytes([26, 4]), [(mint, False, True)] + [(a, False, True) for a in accounts])


# ---- plan / execute ------------------------------------------------------------------------------
def plan(payer: str, ixs: list[Instruction], labels: list[str], priority_sol: float = DEFAULT_PRIORITY_SOL,
         cu_limit: int = 400_000, allow_proxy: bool = True, watch: list[str] | None = None) -> dict:
    """Build + simulateTransaction. If `payer` has no SOL the fee payer cannot be swapped for these
    transactions (the payer is part of what is being checked), so the simulation just reports it."""
    if not ixs:
        return {"ok": None, "nothing": True, "instructions": labels, "payer": payer, "tx": None}
    tx = T.compile_v1(payer, ixs, T.latest_blockhash(), int(round(priority_sol * 1e9)), cu_limit)
    addrs = [payer] + [w for w in (watch or []) if w != payer]
    r = T.simulate(tx, addrs)
    pre = T.rpc.accounts(addrs)
    deltas = {}
    for a, before, after in zip(addrs, pre, r["post_lamports"] + [None] * len(addrs)):
        if after is not None:
            deltas[a] = (after - (before["lamports"] if before else 0)) / 1e9
    return {"ok": r["ok"], "err": r["err"], "err_name": create.explain_err(r["err"]), "logs": r["logs"],
            "units": r["units"], "instructions": labels, "payer": payer, "tx_bytes": len(bytes(tx)),
            "n_signers": tx.n_sig, "sol_delta": deltas, "events": r["events"], "tx": tx,
            "fee_sol": (BASE_FEE * tx.n_sig) / 1e9 + priority_sol}


def execute(wallet_id: int, ixs: list[Instruction], labels: list[str], event: str, detail: dict | None = None,
            priority_sol: float = DEFAULT_PRIORITY_SOL, cu_limit: int = 400_000) -> dict:
    """SENDS A REAL TRANSACTION signed by one local wallet. Simulates first and refuses if that fails."""
    w = next((r for r in wallets.rows() if r["id"] == wallet_id), None)
    if not w:
        raise ValueError("unknown wallet id")
    pre = plan(w["pubkey"], ixs, labels, priority_sol, cu_limit)
    if pre.get("nothing"):
        raise ValueError("nothing to do")
    if not pre["ok"]:
        raise ValueError(f"pre-send simulation failed: {pre.get('err_name') or pre['err']}")
    if pre["n_signers"] != 1:
        raise ValueError("this transaction needs a signer other than the local wallet; not sending")
    kp: Keypair = wallets.keypair(wallet_id)
    tx = T.compile_v1(w["pubkey"], ixs, T.latest_blockhash(), int(round(priority_sol * 1e9)), cu_limit)
    tx.sign([kp])
    ok, sig, e = T.send_and_confirm(tx)
    row = {"t": time.time(), "event": event, "ok": ok, "sig": sig, "error": e, "wallet": w["pubkey"],
           "wallet_id": wallet_id, "instructions": labels, **(detail or {})}
    create.record(row)
    return {**row, "solscan": f"https://solscan.io/tx/{sig}"}


def public(p: dict) -> dict:
    """A plan without the transaction object (safe to print or return over HTTP)."""
    return {k: v for k, v in p.items() if k != "tx"}


# ---- balances ----------------------------------------------------------------------------------------
def token_accounts(owner: str) -> list[dict]:
    """Every token account `owner` holds under both token programs."""
    out = []
    for prog in (F.TOKEN, F.TOKEN22):
        r = T.rpc.call("getTokenAccountsByOwner", [owner, {"programId": prog}, {"encoding": "jsonParsed"}])
        for it in (r or {}).get("value", []):
            info = it["account"]["data"]["parsed"]["info"]
            amt = info["tokenAmount"]
            exts = info.get("extensions") or []
            ext = [e.get("extension") for e in exts]
            withheld = sum(int((e.get("state") or {}).get("withheldAmount") or 0) for e in exts
                           if e.get("extension") == "transferFeeAmount")
            out.append({"account": it["pubkey"], "mint": info["mint"], "amount": int(amt["amount"]),
                        "decimals": amt["decimals"], "ui": float(amt.get("uiAmountString") or 0), "program": prog,
                        "rent": it["account"]["lamports"], "state": info.get("state"),
                        "is_native": bool(info.get("isNative")), "extensions": ext, "withheld": withheld,
                        "close_authority": info.get("closeAuthority")})
    return out


def balances(with_fees: bool = False) -> list[dict]:
    rows = wallets.rows()
    if not rows:
        return []
    sols = T.rpc.accounts([r["pubkey"] for r in rows])
    done = create.launched_wallets()
    for r, acc in zip(rows, sols):
        r["sol"] = (acc["lamports"] if acc else 0) / 1e9
        r["tokens"] = token_accounts(r["pubkey"])
        empty = [t for t in r["tokens"] if closable(t, r["pubkey"])]
        r["empty_accounts"] = len(empty)
        r["reclaimable_rent_sol"] = sum(t["rent"] for t in empty) / 1e9
        r["launched_here"] = done.get(r["pubkey"], {}).get("mint")
        if with_fees:
            st = F.status(T.rpc, r["pubkey"], mints=[r["launched_here"]] if r["launched_here"] else [])
            r["claimable_sol"] = st["total"]
    return rows


# ---- close empty token accounts ----------------------------------------------------------------------
def closable(t: dict, owner: str) -> bool:
    """An account its owner can close now: balance 0, not frozen, nobody else holds the right to close
    it, and (Token-2022) no confidential balance. Withheld transfer fees are harvested first."""
    if t["amount"] != 0 or t.get("state") == "frozen":
        return False
    if t.get("close_authority") not in (None, "", owner):
        return False
    return "confidentialTransferAccount" not in (t.get("extensions") or [])


def close_empty_plan(owner: str, tokens: list[dict] | None = None) -> list[tuple[list[Instruction], list[str], dict]]:
    """One (ixs, labels, detail) per transaction. Rent goes back to the owner. Accounts that hold
    tokens are never touched; frozen accounts, accounts somebody else may close and accounts with a
    confidential balance are skipped (any one of them would make the whole transaction fail)."""
    tokens = token_accounts(owner) if tokens is None else tokens
    empty = [t for t in tokens if closable(t, owner)]
    out = []
    for i in range(0, len(empty), CLOSE_PER_TX):
        chunk = empty[i:i + CLOSE_PER_TX]
        ixs, labels = [], []
        for t in chunk:
            if t.get("withheld"):
                ixs.append(harvest_withheld_ix(t["mint"], [t["account"]], t["program"]))
                labels.append(f"Token2022.HarvestWithheldTokensToMint {t['account'][:6]}... (withheld transfer fee "
                              "goes to the mint so the account can close)")
            ixs.append(F.close_token_account_ix(t["account"], owner, owner, t["program"]))
            labels.append(f"Token.CloseAccount {t['account'][:6]}... (mint {t['mint'][:6]}..., rent {t['rent'] / 1e9:.6f} SOL)")
        out.append((ixs, labels, {"closed": [t["account"] for t in chunk], "rent_sol": sum(t["rent"] for t in chunk) / 1e9}))
    return out


# ---- sweep ----------------------------------------------------------------------------------------------
def check_destination(dest: str, sources: list[str]) -> str:
    dest = (dest or "").strip()
    if not T.s.is_valid_pubkey(dest) or len(dest) < 32:
        raise ValueError("destination is not a valid Solana address")
    if dest in sources:
        raise ValueError("destination is the wallet being swept")
    return dest


def sweep_plan(owner: str, dest: str, sol: bool = True, tokens: bool = False, mints: list[str] | None = None,
               priority_sol: float = DEFAULT_PRIORITY_SOL, keep_lamports: int = 0,
               held: list[dict] | None = None, lamports: int | None = None) -> list[tuple[list[Instruction], list[str], dict]]:
    """Transactions that move `owner`'s tokens and/or SOL to `dest`. Token transfers go first (each
    creates the destination token account if needed, then closes the emptied source account so its
    rent comes back); the SOL transfer is last and sends everything left minus the fee.

    `dest` is whatever the user typed. There is no default, no saved address book, and no path that
    picks a destination for the user."""
    dest = check_destination(dest, [owner])
    out: list[tuple[list[Instruction], list[str], dict]] = []
    n_token_tx = 0
    if tokens:
        held = token_accounts(owner) if held is None else held
        move = [t for t in held if t["amount"] > 0 and not t["is_native"] and t.get("state") != "frozen"
                and (not mints or t["mint"] in mints)]
        for i in range(0, len(move), TOKENS_PER_TX):
            chunk = move[i:i + TOKENS_PER_TX]
            ixs, labels = [], []
            for t in chunk:
                dst_acct = F.ata(dest, t["mint"], t["program"])
                ixs.append(F.ata_idempotent_ix(owner, dest, t["mint"], t["program"]))
                ixs.append(transfer_checked_ix(t["account"], t["mint"], dst_acct, owner, t["amount"], t["decimals"], t["program"]))
                labels.append(f"Token.TransferChecked {t['ui']:g} of {t['mint'][:6]}... -> {dest[:6]}... (creates its token account if missing)")
                if t.get("withheld"):
                    ixs.append(harvest_withheld_ix(t["mint"], [t["account"]], t["program"]))
                    labels.append(f"Token2022.HarvestWithheldTokensToMint {t['account'][:6]}...")
                ixs.append(F.close_token_account_ix(t["account"], owner, owner, t["program"]))
                labels.append(f"Token.CloseAccount {t['account'][:6]}... (rent back to the wallet)")
            out.append((ixs, labels, {"kind": "tokens", "mints": [t["mint"] for t in chunk], "dest": dest}))
        n_token_tx = len(out)
    if sol:
        bal = T.balance(owner) if lamports is None else lamports
        fee_each = BASE_FEE + int(round(priority_sol * 1e9))
        # ATAs created at the destination cost rent the wallet has to cover; the simulation is the judge.
        amount = bal - fee_each - keep_lamports if not n_token_tx else None
        if amount is not None and amount <= 0:
            if not out:
                raise ValueError(f"nothing to sweep: {bal / 1e9:.6f} SOL does not cover the fee")
        else:
            label = (f"System.Transfer {amount / 1e9:.9f} SOL -> {dest}" if amount is not None
                     else f"System.Transfer (all remaining SOL after the token transfers) -> {dest}")
            out.append(([transfer_ix(owner, dest, amount)] if amount is not None else [], [label],
                        {"kind": "sol", "dest": dest, "lamports": amount, "after_tokens": n_token_tx > 0,
                         "keep_lamports": keep_lamports}))
    return out


def sol_sweep_now(owner: str, dest: str, priority_sol: float = DEFAULT_PRIORITY_SOL, keep_lamports: int = 0):
    """The SOL leg, sized from the live balance. Used after token transfers have landed."""
    return sweep_plan(owner, dest, sol=True, tokens=False, priority_sol=priority_sol, keep_lamports=keep_lamports)[0]


def rpc_label() -> str:
    return config.rpc_label()
