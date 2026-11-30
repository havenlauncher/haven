"""feetools.py: creator fees. Read what is claimable, build the claim, split fees between addresses.

Where a creator's fee can sit (pump docs: COLLECT_CREATOR_FEE.md, SWEEP_FEES.md, CREATOR_FEE_SHARING.md):

  on the bonding curve   BondingCurve.creator_fee   v3 trades keep it there      pump.sweep_creator_fee
  pump creator vault     lamports / quote tokens    v2 trades pay it per trade   pump.collect_creator_fee_v2
  on the PumpSwap pool   Pool.creator_fees          v2 pool trades               pump_amm.sweep_creator_fee
  PumpSwap creator vault WSOL / quote tokens        v1 pool trades               pump_amm.collect_coin_creator_fee

All four instructions are permissionless and can only pay the coin's recorded creator, so claiming
for an address you do not hold the key of (a fee wallet set with --creator) is safe: any local
wallet can pay the transaction fee and the money still lands at the creator.

Fee sharing (splitting one coin's creator fee between up to 10 addresses) lives in the Pump Fees
program: create_fee_sharing_config + update_fee_shares_v2 (signed by the creator, FINAL after the
first update), then anyone can run distribute_creator_fees_v2.

Everything here builds instructions and reads chain state. Nothing signs or sends; see ops.py.
"""
from __future__ import annotations

import struct

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey

from . import quotes as Q
from . import solrpc as s

P = Pubkey.from_string
PUMP, PUMP_FEES, PUMP_AMM = s.PUMP, s.PUMP_FEES, Q.PUMP_AMM
SYSTEM = "11111111111111111111111111111111"
TOKEN, TOKEN22 = Q.TOKEN, Q.TOKEN22
EVT = s.pda([b"__event_authority"], PUMP)
AMM_EVT = s.pda([b"__event_authority"], PUMP_AMM)
FEES_EVT = s.pda([b"__event_authority"], PUMP_FEES)
GLOBAL = s.pda([b"global"], PUMP)
AMM_GLOBAL_CONFIG = s.pda([b"global_config"], PUMP_AMM)
RENT_TOKEN_ACCOUNT = 2_039_280
MAX_SHAREHOLDERS = 10

# Anchor discriminators = sha256("global:<name>")[:8]; tests/test_tools.py re-derives every one.
DISC = {
    "collect_creator_fee_v2": bytes.fromhex("cf118af204221338"),
    "sweep_creator_fee": bytes.fromhex("20f6bf3408c949ba"),             # same name on pump and pump_amm
    "claim_cashback_v2": bytes.fromhex("7af3cc415e741d37"),
    "distribute_creator_fees_v2": bytes.fromhex("ffcb134ff444089f"),
    "collect_coin_creator_fee": bytes.fromhex("a039592ab58b2b42"),
    "transfer_creator_fees_to_pump_v2": bytes.fromhex("01214eb921432c5c"),
    "create_fee_sharing_config": bytes.fromhex("c34e564c6f34fbd5"),
    "update_fee_shares_v2": bytes.fromhex("6ffb31064e4e6a12"),
}


def _ix(program: str, data: bytes, accts) -> Instruction:
    return Instruction(P(program), data, [AccountMeta(P(a), sg, w) for a, sg, w in accts])


def ata(owner: str, mint: str, prog: str) -> str:
    return Q.ata(owner, mint, prog)


def amm_vault_authority(creator: str) -> str:
    return s.pda([b"creator_vault", s.pk(creator)], PUMP_AMM)


def ata_idempotent_ix(payer: str, owner: str, mint: str, prog: str) -> Instruction:
    return _ix(s.ATA_PROGRAM, bytes([1]), [(payer, True, True), (ata(owner, mint, prog), False, True),
                                           (owner, False, False), (mint, False, False), (SYSTEM, False, False),
                                           (prog, False, False)])


def close_token_account_ix(account: str, dest: str, owner: str, prog: str = TOKEN) -> Instruction:
    """SPL Token CloseAccount: only works on an account with a zero token balance (or wrapped SOL)."""
    return _ix(prog, bytes([9]), [(account, False, True), (dest, False, True), (owner, True, False)])


# ---- claim instructions --------------------------------------------------------------------------
def sweep_creator_fee_ix(payer: str, mint: str, creator: str, quote: Q.Quote) -> Instruction:
    """pump.sweep_creator_fee: BondingCurve.creator_fee -> the creator vault of bonding_curve.creator."""
    curve = s.bonding_curve_pda(mint)
    vault = s.creator_vault_pda(creator)
    return _ix(PUMP, DISC["sweep_creator_fee"], [
        (payer, True, True), (GLOBAL, False, False), (mint, False, False), (quote.mint, False, False),
        (quote.token_program, False, False), (s.ATA_PROGRAM, False, False), (SYSTEM, False, False),
        (curve, False, True), (ata(curve, quote.mint, quote.token_program), False, True),
        (vault, False, True), (ata(vault, quote.mint, quote.token_program), False, True),
        (EVT, False, False), (PUMP, False, False)])


def collect_creator_fee_v2_ix(creator: str, quote: Q.Quote) -> Instruction:
    """pump.collect_creator_fee_v2: creator vault -> creator (lamports for SOL, quote tokens otherwise)."""
    vault = s.creator_vault_pda(creator)
    return _ix(PUMP, DISC["collect_creator_fee_v2"], [
        (creator, False, True), (ata(creator, quote.mint, quote.token_program), False, True),
        (vault, False, True), (ata(vault, quote.mint, quote.token_program), False, True),
        (quote.mint, False, False), (quote.token_program, False, False), (s.ATA_PROGRAM, False, False),
        (SYSTEM, False, False), (EVT, False, False), (PUMP, False, False)])


def amm_sweep_creator_fee_ix(payer: str, pool: str, pool_quote_vault: str, coin_creator: str,
                             quote: Q.Quote) -> Instruction:
    """pump_amm.sweep_creator_fee: Pool.creator_fees -> the coin creator's PumpSwap vault."""
    auth = amm_vault_authority(coin_creator)
    return _ix(PUMP_AMM, DISC["sweep_creator_fee"], [
        (payer, True, True), (AMM_GLOBAL_CONFIG, False, False), (pool, False, True), (quote.mint, False, False),
        (quote.token_program, False, False), (pool_quote_vault, False, True), (auth, False, False),
        (ata(auth, quote.mint, quote.token_program), False, True), (SYSTEM, False, False),
        (s.ATA_PROGRAM, False, False), (AMM_EVT, False, False), (PUMP_AMM, False, False)])


def collect_coin_creator_fee_ix(creator: str, quote: Q.Quote) -> Instruction:
    """pump_amm.collect_coin_creator_fee: PumpSwap creator vault -> the creator's quote token account
    (wrapped SOL for SOL-paired coins). Both token accounts must already exist."""
    auth = amm_vault_authority(creator)
    return _ix(PUMP_AMM, DISC["collect_coin_creator_fee"], [
        (quote.mint, False, False), (quote.token_program, False, False), (creator, False, False),
        (auth, False, False), (ata(auth, quote.mint, quote.token_program), False, True),
        (ata(creator, quote.mint, quote.token_program), False, True), (AMM_EVT, False, False),
        (PUMP_AMM, False, False)])


def claim_cashback_v2_ix(user: str, quote: Q.Quote) -> Instruction:
    """pump.claim_cashback_v2: cashback accrued by `user` on existing cashback coins. Permissionless."""
    uva = s.pda([b"user_volume_accumulator", s.pk(user)], PUMP)
    return _ix(PUMP, DISC["claim_cashback_v2"], [
        (user, False, True), (uva, False, True), (quote.mint, False, False), (quote.token_program, False, False),
        (s.ATA_PROGRAM, False, False), (ata(uva, quote.mint, quote.token_program), False, True),
        (ata(user, quote.mint, quote.token_program), False, True), (SYSTEM, False, False), (EVT, False, False),
        (PUMP, False, False)])


# ---- fee sharing -----------------------------------------------------------------------------------
def create_fee_sharing_config_ix(payer: str, mint: str, pool: str | None = None) -> Instruction:
    """pump_fees.create_fee_sharing_config. payer must be the coin's creator. The config PDA becomes the
    coin's creator; shares start as [(creator, 100%)]. `pool` is required once the coin has migrated;
    an absent optional account is passed as the program id (Anchor convention)."""
    return _ix(PUMP_FEES, DISC["create_fee_sharing_config"], [
        (FEES_EVT, False, False), (PUMP_FEES, False, False), (payer, True, True), (GLOBAL, False, False),
        (mint, False, False), (s.sharing_config_pda(mint), False, True), (SYSTEM, False, False),
        (s.bonding_curve_pda(mint), False, True), (PUMP, False, False), (EVT, False, False),
        (pool, False, True) if pool else (PUMP_FEES, False, False),
        (PUMP_AMM, False, False), (AMM_EVT, False, False)])


def encode_shareholders(shares: list[tuple[str, int]]) -> bytes:
    out = struct.pack("<I", len(shares))
    for addr, bps in shares:
        out += s.pk(addr) + struct.pack("<H", int(bps))
    return out


def check_shares(shares: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """The program's own rules, checked before anything is built: 1..10 holders, no duplicates, every
    share > 0, total exactly 10,000 bps."""
    if not shares:
        raise ValueError("at least one shareholder is required")
    if len(shares) > MAX_SHAREHOLDERS:
        raise ValueError(f"at most {MAX_SHAREHOLDERS} shareholders")
    seen = set()
    for addr, bps in shares:
        if not s.is_valid_pubkey(addr) or addr == SYSTEM:
            raise ValueError(f"not a valid address: {addr}")
        if addr in seen:
            raise ValueError(f"duplicate shareholder {addr}")
        seen.add(addr)
        if int(bps) <= 0:
            raise ValueError("every share must be above 0 bps")
    total = sum(int(b) for _, b in shares)
    if total != 10_000:
        raise ValueError(f"shares must total 10000 bps (100%); got {total}")
    return [(a, int(b)) for a, b in shares]


def parse_shares(items: list[str]) -> list[tuple[str, int]]:
    """["<address>:<bps>", ...] -> [(address, bps)]. A percent sign means percent: "<address>:25%"."""
    out = []
    for it in items:
        addr, _, amt = it.strip().partition(":")
        if not amt:
            raise ValueError(f'share "{it}" must look like <address>:<bps> or <address>:<percent>%')
        bps = round(float(amt[:-1]) * 100) if amt.endswith("%") else int(amt)
        out.append((addr.strip(), bps))
    return check_shares(out)


def update_fee_shares_v2_ix(authority: str, mint: str, shares: list[tuple[str, int]], quote: Q.Quote,
                            current: list[str], pool: str | None = None) -> Instruction:
    """pump_fees.update_fee_shares_v2: set the FINAL split. authority = sharing_config.admin (the creator
    who made the config). `current` = the shareholders stored right now, in order: pending fees are
    paid out to them before the new split applies. For a migrated coin the PumpSwap pool goes last in
    the remaining accounts (the program checks it has no unswept creator fee); this is not in the
    public docs and was established by simulation."""
    shares = check_shares(shares)
    cfg = s.sharing_config_pda(mint)
    vault = s.creator_vault_pda(cfg)
    auth = amm_vault_authority(cfg)
    accts = [
        (FEES_EVT, False, False), (PUMP_FEES, False, False), (authority, True, True), (GLOBAL, False, False),
        (mint, False, False), (cfg, False, True), (s.bonding_curve_pda(mint), False, False),
        (vault, False, True), (ata(vault, quote.mint, quote.token_program), False, True), (SYSTEM, False, False),
        (PUMP, False, False), (EVT, False, False), (PUMP_AMM, False, False), (AMM_EVT, False, False),
        (quote.mint, False, False), (quote.token_program, False, False), (s.ATA_PROGRAM, False, False),
        (auth, False, True), (ata(auth, quote.mint, quote.token_program), False, True)]
    accts += _shareholder_accounts(current, quote)
    if pool:
        accts.append((pool, False, False))
    return _ix(PUMP_FEES, DISC["update_fee_shares_v2"] + encode_shareholders(shares), accts)


def _shareholder_accounts(holders: list[str], quote: Q.Quote) -> list:
    rem = [(h, False, True) for h in holders]
    if not quote.is_sol:
        rem += [(ata(h, quote.mint, quote.token_program), False, True) for h in holders]
    return rem


def transfer_creator_fees_to_pump_v2_ix(payer: str, coin_creator: str, quote: Q.Quote) -> Instruction:
    """pump_amm.transfer_creator_fees_to_pump_v2: PumpSwap creator vault -> pump creator vault, so a
    sharing config's pool-side fees can be distributed. Permissionless."""
    auth = amm_vault_authority(coin_creator)
    vault = s.creator_vault_pda(coin_creator)
    return _ix(PUMP_AMM, DISC["transfer_creator_fees_to_pump_v2"], [
        (payer, True, True), (quote.mint, False, False), (quote.token_program, False, False), (SYSTEM, False, False),
        (s.ATA_PROGRAM, False, False), (coin_creator, False, False), (auth, False, True),
        (ata(auth, quote.mint, quote.token_program), False, True), (vault, False, True),
        (ata(vault, quote.mint, quote.token_program), False, True), (AMM_EVT, False, False), (PUMP_AMM, False, False)])


def distribute_creator_fees_v2_ix(payer: str, mint: str, quote: Q.Quote, holders: list[str],
                                  initialize_ata: bool = True) -> Instruction:
    """pump.distribute_creator_fees_v2: pay the sharing config's vault out to its shareholders. Permissionless."""
    cfg = s.sharing_config_pda(mint)
    vault = s.creator_vault_pda(cfg)
    accts = [
        (payer, True, True), (mint, False, False), (s.bonding_curve_pda(mint), False, False), (cfg, False, False),
        (vault, False, True), (SYSTEM, False, False), (EVT, False, False), (PUMP, False, False),
        (ata(vault, quote.mint, quote.token_program), False, True), (quote.mint, False, False),
        (quote.token_program, False, False), (s.ATA_PROGRAM, False, False)]
    accts += _shareholder_accounts(holders, quote)
    return _ix(PUMP, DISC["distribute_creator_fees_v2"] + bytes([1 if initialize_ata else 0]), accts)


# ---- chain reads -------------------------------------------------------------------------------------
def _amount(acc: dict | None) -> int:
    return int.from_bytes(acc["data"][64:72], "little") if acc and len(acc["data"]) >= 72 else 0


def decode_pool_fees(data: bytes) -> dict:
    """Trailing Pool fields (older, shorter accounts read as 0): coin_creator ... protocol_fees, creator_fees."""
    f = Q.decode_pool(data)
    o = 243 + 1 + 1 + 16 + 8 + 1 + 1  # is_mayhem, is_cashback, virtual_quote_reserves i128, fee bps, 2 flags
    f["protocol_fees"] = int.from_bytes(data[o:o + 8], "little") if len(data) >= o + 8 else 0
    f["creator_fees"] = int.from_bytes(data[o + 8:o + 16], "little") if len(data) >= o + 16 else 0
    return f


def coin_info(rpc: s.Rpc, mint: str) -> dict:
    """Curve + pool + sharing-config facts for one pump coin. Raises ValueError if it is not one."""
    curve_addr, cfg_addr = s.bonding_curve_pda(mint), s.sharing_config_pda(mint)
    c_acc, cfg_acc = rpc.accounts([curve_addr, cfg_addr])
    if not c_acc or c_acc["owner"] != PUMP:
        raise ValueError(f"{mint} is not a pump.fun coin (no bonding curve account)")
    _, curve = s.decode_account(PUMP, c_acc["data"])
    qm = curve.get("quote_mint") or Q.DEFAULT_PK
    quote_mint = s.WSOL if qm == Q.DEFAULT_PK else qm
    out = {"mint": mint, "bonding_curve": curve_addr, "creator": curve["creator"], "complete": bool(curve.get("complete")),
           "quote_mint": quote_mint, "unswept_curve": int(curve.get("creator_fee") or 0),
           "holder_reward": bool(curve.get("is_holder_reward")), "mayhem": bool(curve.get("is_mayhem_mode")),
           "sharing_config": None, "pool": None, "unswept_pool": 0}
    if cfg_acc and cfg_acc["owner"] == PUMP_FEES:
        name, cfg = s.decode_account(PUMP, cfg_acc["data"])  # SharingConfig is declared in the pump IDL too
        if name == "SharingConfig":
            out["sharing_config"] = {"address": cfg_addr, "admin": cfg.get("admin"), "status": cfg.get("status"),
                                     "admin_revoked": cfg.get("admin_revoked"), "version": cfg.get("version"),
                                     "shareholders": [(x["address"], x["share_bps"]) for x in cfg.get("shareholders") or []]}
    if out["complete"]:
        pool_addr = Q.canonical_pool_pda(mint, quote_mint)
        p_acc = rpc.account(pool_addr)
        if p_acc and p_acc["owner"] == PUMP_AMM:
            pf = decode_pool_fees(p_acc["data"])
            out["pool"] = {"address": pool_addr, "quote_vault": pf["pool_quote_token_account"],
                           "coin_creator": pf["coin_creator"]}
            out["unswept_pool"] = pf["creator_fees"]
    return out


def quote_for(rpc: s.Rpc, quote_mint: str) -> Q.Quote:
    """A Quote good enough for fee instructions (mint + token program + decimals + symbol)."""
    if quote_mint in (s.WSOL, Q.DEFAULT_PK):
        return Q.SOL
    f = Q.mint_facts(rpc, [quote_mint])[quote_mint]
    return Q.Quote(mint=quote_mint, symbol=f["symbol"], decimals=f["decimals"], token_program=f["token_program"],
                   source="listed")


def status(rpc: s.Rpc, creator: str, quote: Q.Quote | None = None, mints: list[str] | None = None) -> dict:
    """What `creator` can claim right now in one quote asset (SOL by default). Read-only."""
    quote = quote or Q.SOL
    vault, auth = s.creator_vault_pda(creator), amm_vault_authority(creator)
    v_ata, a_ata = ata(vault, quote.mint, quote.token_program), ata(auth, quote.mint, quote.token_program)
    c_ata = ata(creator, quote.mint, quote.token_program)
    acc_c, acc_v, acc_vata, acc_aata, acc_cata, acc_rent = rpc.accounts(
        [creator, vault, v_ata, a_ata, c_ata, s.RENT_SYSVAR])
    owned_by_fees = bool(acc_c and acc_c["owner"] == PUMP_FEES)
    if quote.is_sol:
        rent = s.rent_exempt_empty(acc_rent["data"] if acc_rent else b"")
        have = acc_v["lamports"] if acc_v else 0
        vault_units, vault_missing = max(0, have - rent), max(0, rent - have)
    else:
        vault_units, vault_missing = _amount(acc_vata), 0
    amm_units = _amount(acc_aata)
    coins, unswept_curve, unswept_pool = [], 0, 0
    for m in mints or []:
        try:
            ci = coin_info(rpc, m)
        except ValueError as e:
            coins.append({"mint": m, "error": str(e)})
            continue
        mine = ci["creator"] == creator and ci["quote_mint"] == quote.mint
        pool_mine = bool(ci["pool"]) and ci["pool"]["coin_creator"] == creator and ci["quote_mint"] == quote.mint
        ci["counts"] = mine or pool_mine
        if mine:
            unswept_curve += ci["unswept_curve"]
        if pool_mine:
            unswept_pool += ci["unswept_pool"]
        coins.append(ci)
    total = vault_units + amm_units + unswept_curve + unswept_pool
    # A creator vault that does not exist yet has to be funded once; a claim cannot take that back out.
    deposit = vault_missing if unswept_curve > 0 else 0
    return {"creator": creator, "quote": quote.symbol, "quote_mint": quote.mint, "decimals": quote.decimals,
            "vault": vault, "vault_units": vault_units, "amm_vault_authority": auth, "amm_vault_account": a_ata,
            "amm_vault_exists": acc_aata is not None, "amm_units": amm_units,
            "creator_quote_account_exists": acc_cata is not None, "unswept_curve": unswept_curve,
            "unswept_pool": unswept_pool, "total_units": total, "deposit": deposit, "total": total / 10 ** quote.decimals,
            "coins": coins, "is_sharing_config": owned_by_fees}


def claim_plan(st: dict, payer: str, quote: Q.Quote | None = None) -> tuple[list[Instruction], list[str]]:
    """Instructions that move everything in `st` (from status()) to the creator. ([], []) if nothing to do.

    Order: sweep what is still on curves/pools into the vaults, then empty the vaults. For a SOL-paired
    PumpSwap claim the fee arrives as wrapped SOL; it is unwrapped (account closed) only when the payer
    IS the creator, because closing needs the creator's signature.
    """
    quote = quote or Q.SOL
    creator = st["creator"]
    if st.get("is_sharing_config"):
        raise ValueError("this creator is a fee-sharing config: use `fees distribute --mint <mint>` instead")
    ixs: list[Instruction] = []
    labels: list[str] = []
    for ci in st["coins"]:
        if ci.get("error") or not ci.get("counts"):
            continue
        if ci["creator"] == creator and ci["unswept_curve"] > 0:
            ixs.append(sweep_creator_fee_ix(payer, ci["mint"], creator, quote))
            labels.append(f"pump.sweep_creator_fee {ci['mint'][:6]}... ({ci['unswept_curve']} units on the curve)")
        if ci["pool"] and ci["pool"]["coin_creator"] == creator and ci["unswept_pool"] > 0:
            ixs.append(amm_sweep_creator_fee_ix(payer, ci["pool"]["address"], ci["pool"]["quote_vault"], creator, quote))
            labels.append(f"pump_amm.sweep_creator_fee {ci['mint'][:6]}... ({ci['unswept_pool']} units on the pool)")
    amm = st["amm_units"] + st["unswept_pool"]
    pump_side = st["vault_units"] + st["unswept_curve"]
    if amm > 0 or (not quote.is_sol and pump_side > 0):
        ixs.append(ata_idempotent_ix(payer, creator, quote.mint, quote.token_program))
        labels.append(f"AssociatedToken.CreateIdempotent (creator's {'wrapped SOL' if quote.is_sol else quote.symbol} account)")
    if amm > 0:
        ixs.append(collect_coin_creator_fee_ix(creator, quote))
        labels.append(f"pump_amm.collect_coin_creator_fee ({amm} units)")
        if quote.is_sol and payer == creator:
            ixs.append(close_token_account_ix(ata(creator, s.WSOL, TOKEN), creator, creator))
            labels.append("Token.CloseAccount (unwrap the wrapped SOL to the creator)")
        elif quote.is_sol:
            labels.append("note: PumpSwap fees arrive as wrapped SOL in the creator's token account "
                          "(only the creator can unwrap it)")
    if pump_side > 0:
        ixs.append(collect_creator_fee_v2_ix(creator, quote))
        labels.append(f"pump.collect_creator_fee_v2 ({pump_side} units)")
    return ixs, labels


def share_plan(rpc: s.Rpc, payer: str, mint: str, shares: list[tuple[str, int]]) -> tuple[list[Instruction], list[str], dict]:
    """Create the sharing config if the coin has none, then set the final split. payer must be the
    coin's creator (or the config's admin if the config already exists)."""
    shares = check_shares(shares)
    ci = coin_info(rpc, mint)
    if ci["holder_reward"]:
        raise ValueError("holder-rewards coins have no creator fee to split")
    quote = quote_for(rpc, ci["quote_mint"])
    ixs: list[Instruction] = []
    labels: list[str] = []
    cfg = ci["sharing_config"]
    if cfg is None:
        if ci["unswept_curve"] > 0:
            ixs.append(sweep_creator_fee_ix(payer, mint, ci["creator"], quote))
            labels.append("pump.sweep_creator_fee (required before the creator changes)")
        if ci["pool"] and ci["unswept_pool"] > 0:
            ixs.append(amm_sweep_creator_fee_ix(payer, ci["pool"]["address"], ci["pool"]["quote_vault"],
                                                ci["pool"]["coin_creator"], quote))
            labels.append("pump_amm.sweep_creator_fee (required before the creator changes)")
        ixs.append(create_fee_sharing_config_ix(payer, mint, ci["pool"]["address"] if ci["pool"] else None))
        labels.append("pump_fees.create_fee_sharing_config (the config becomes the coin's creator)")
        current = [ci["creator"]]
    else:
        if cfg["admin_revoked"]:
            raise ValueError("this coin's fee split was already set and is final (admin revoked)")
        current = [a for a, _ in cfg["shareholders"]]
    if not quote.is_sol:
        # The config's vaults are brand new; on a token pair their quote token accounts must exist first.
        cfg_addr = s.sharing_config_pda(mint)
        owners = [s.creator_vault_pda(cfg_addr)] + ([amm_vault_authority(cfg_addr)] if ci["pool"] else [])
        for owner in owners:
            ixs.append(ata_idempotent_ix(payer, owner, quote.mint, quote.token_program))
            labels.append(f"AssociatedToken.CreateIdempotent ({quote.symbol} account of the config's vault)")
    ixs.append(update_fee_shares_v2_ix(payer, mint, shares, quote, current,
                                       pool=ci["pool"]["address"] if ci["pool"] else None))
    labels.append("pump_fees.update_fee_shares_v2 (FINAL: " + ", ".join(f"{a[:6]}... {b / 100:g}%" for a, b in shares) + ")")
    return ixs, labels, ci


def distribute_plan(rpc: s.Rpc, payer: str, mint: str) -> tuple[list[Instruction], list[str], dict]:
    """Pay a sharing config's accrued fees to its shareholders. Anyone can run it."""
    ci = coin_info(rpc, mint)
    cfg = ci["sharing_config"]
    if cfg is None:
        raise ValueError("this coin has no fee-sharing config: claim with `fees claim` instead")
    quote = quote_for(rpc, ci["quote_mint"])
    holders = [a for a, _ in cfg["shareholders"]]
    ixs: list[Instruction] = []
    labels: list[str] = []
    if ci["pool"]:
        if ci["unswept_pool"] > 0:
            ixs.append(amm_sweep_creator_fee_ix(payer, ci["pool"]["address"], ci["pool"]["quote_vault"],
                                                ci["pool"]["coin_creator"], quote))
            labels.append("pump_amm.sweep_creator_fee")
        auth = amm_vault_authority(cfg["address"])
        if rpc.account(ata(auth, quote.mint, quote.token_program)):
            ixs.append(transfer_creator_fees_to_pump_v2_ix(payer, cfg["address"], quote))
            labels.append("pump_amm.transfer_creator_fees_to_pump_v2")
    if ci["unswept_curve"] > 0:
        ixs.append(sweep_creator_fee_ix(payer, mint, ci["creator"], quote))
        labels.append("pump.sweep_creator_fee")
    ixs.append(distribute_creator_fees_v2_ix(payer, mint, quote, holders))
    labels.append("pump.distribute_creator_fees_v2 -> " + ", ".join(f"{a[:6]}... {b / 100:g}%" for a, b in cfg["shareholders"]))
    return ixs, labels, ci
