"""pumptx.py: build a pump.fun create_v2 (+ optional dev buy) transaction natively with solders.

Layout follows real pump.fun creates read from mainnet in November 2026 (v1 transactions,
maxSupportedTransactionVersion=1; priority fee + CU limit live in the v1 header, not in
ComputeBudget instructions):
  pump create_v2   (Token-2022 mint, metadata in the mint, mayhem accounts always passed)
  ATA create_idempotent (user's Token-2022 ATA for the new mint)       \\ only with a dev buy
  pump buy_v2      (SOL quote, amount + max_sol_cost, 24-byte data)    /
No third-party program, no tip transfer, no other wallet. One signer pair: dev wallet + mint keypair.

Building and simulating never need a private key. send_and_confirm() is only called from the
confirmed send paths (launcher/create.py), never on import and never from a dry run.
"""
from __future__ import annotations

import base64
import json
import random
import struct
import threading
import time
from dataclasses import dataclass, field

import base58
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature

from . import config, fees
from . import quotes as Q
from . import solrpc as s

P = Pubkey.from_string
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SYSTEM = "11111111111111111111111111111111"
MAYHEM = "MAyhSmzXzV1pTf7LsNkrNwkWKTo4ougAJ1PPg47MD4e"

CREATE_V2 = bytes([214, 144, 76, 236, 95, 139, 49, 180])
BUY_V2 = bytes([184, 23, 238, 97, 103, 197, 211, 61])
BUY_EXACT_QUOTE_IN_V2 = bytes.fromhex("c2ab1c46684d5b2f")
QUOTE_BUY_SLIPPAGE_BPS = int(config.env("LAUNCHER_QUOTE_BUY_SLIPPAGE_BPS", "300"))

GLOBAL = s.pda([b"global"], s.PUMP)
MINT_AUTH = s.pda([b"mint-authority"], s.PUMP)
EVT = s.pda([b"__event_authority"], s.PUMP)
FEE_CONFIG = s.pda([b"fee_config", s.pk(s.PUMP)], s.PUMP_FEES)
GLOBAL_VOL = s.pda([b"global_volume_accumulator"], s.PUMP)
MAYHEM_GLOBAL_PARAMS = s.pda([b"global-params"], MAYHEM)
MAYHEM_SOL_VAULT = s.pda([b"sol-vault"], MAYHEM)
FIRST_BUY_FEE_BPS = config.FIRST_BUY_FEE_BPS
OFFLINE_BLOCKHASH = "11111111111111111111111111111111"  # all-zero hash, for offline builds only

rpc = s.Rpc(url=config.RPC_URL, cache=False)


def ata(owner: str, mint: str, prog: str) -> str:
    return s.pda([s.pk(owner), s.pk(prog), s.pk(mint)], s.ATA_PROGRAM)


def _str(v: str) -> bytes:
    b = v.encode("utf-8")
    return struct.pack("<I", len(b)) + b


# ---- global config (cached) ------------------------------------------------------------------
_GLOBAL: dict = {}
_GLOBAL_T = 0.0
_glock = threading.Lock()


def global_state() -> dict:
    global _GLOBAL, _GLOBAL_T
    with _glock:
        if not _GLOBAL or time.time() - _GLOBAL_T > 300:
            acc = rpc.account(GLOBAL)
            if not acc:
                raise s.RpcError("pump Global account not found on this RPC endpoint")
            _, g = s.decode_account(acc["owner"], acc["data"])
            _GLOBAL, _GLOBAL_T = g, time.time()
        return _GLOBAL


# ---- create options ---------------------------------------------------------------------------
@dataclass
class CreateOpts:
    """Everything create_v2 lets the creator choose. The defaults are a plain SOL-paired coin."""
    quote: Q.Quote = field(default_factory=lambda: Q.SOL)
    creator: str | None = None        # fee recipient recorded on the curve; default: the dev wallet
    mayhem: bool = False              # is_mayhem_mode (SOL / USDC pairs only)
    cashback: bool = False            # is_cashback_enabled: deprecated by pump.fun, create_v2 rejects true
    creator_fee_bps: int = 0          # custom pairs only; 0 = the standard fee schedule
    holder_reward: bool = False       # is_holder_reward: creator fee goes to holders, permanent

    def public(self) -> dict:
        return {"quote": self.quote.public(), "creator": self.creator, "mayhem": self.mayhem,
                "cashback": self.cashback, "creator_fee_bps": self.creator_fee_bps,
                "holder_reward": self.holder_reward}


def _metas(accts) -> list[AccountMeta]:
    return [AccountMeta(P(a), sg, w) for a, sg, w in accts]


# ---- instructions ----------------------------------------------------------------------------
def create_v2_ix(user: str, mint: str, name: str, symbol: str, uri: str, creator: str | None = None,
                 mayhem: bool = False, cashback: bool = False, creator_fee_bps: int = 0,
                 holder_reward: bool = False, quote: Q.Quote | None = None) -> Instruction:
    curve = s.bonding_curve_pda(mint)
    accts = [
        (mint, True, True), (MINT_AUTH, False, False), (curve, False, True),
        (ata(curve, mint, TOKEN22), False, True), (GLOBAL, False, False), (user, True, True),
        (SYSTEM, False, False), (TOKEN22, False, False), (s.ATA_PROGRAM, False, False),
        (MAYHEM, False, True), (MAYHEM_GLOBAL_PARAMS, False, False), (MAYHEM_SOL_VAULT, False, True),
        (s.pda([b"mayhem-state", s.pk(mint)], MAYHEM), False, True),
        (ata(MAYHEM_SOL_VAULT, mint, TOKEN22), False, True),
        (EVT, False, False), (s.PUMP, False, False)]
    # The pair is not an argument: a non-SOL quote is passed as remaining accounts (see quotes.py).
    if quote is not None:
        accts += quote.remaining_accounts(mint)
    # args: name, symbol, uri, creator, is_mayhem_mode: bool, is_cashback_enabled: OptionBool (1 byte),
    #       creator_fee_bps: OptionU64 (8 bytes, 0 = standard schedule), is_holder_reward: OptionBool (1 byte)
    # 11 trailing bytes, exactly as pump.fun's own creates encode them.
    data = (CREATE_V2 + _str(name) + _str(symbol) + _str(uri) + s.pk(creator or user)
            + bytes([1 if mayhem else 0]) + bytes([1 if cashback else 0])
            + int(creator_fee_bps).to_bytes(8, "little") + bytes([1 if holder_reward else 0]))
    return Instruction(P(s.PUMP), data, _metas(accts))


def ata_idempotent_ix(payer: str, owner: str, mint: str, prog: str) -> Instruction:
    accts = [(payer, True, True), (ata(owner, mint, prog), False, True), (owner, False, False),
             (mint, False, False), (SYSTEM, False, False), (prog, False, False)]
    return Instruction(P(s.ATA_PROGRAM), bytes([1]), _metas(accts))


def fee_recipients(mayhem: bool = False) -> tuple[list[str], list[str]]:
    """(protocol fee recipients for this kind of coin, buyback fee recipients), from the Global account."""
    g = global_state()
    if mayhem:
        recips = [x for x in (g.get("reserved_fee_recipients") or []) + [g.get("reserved_fee_recipient")]
                  if x and x != SYSTEM]
    else:
        recips = [x for x in (g.get("fee_recipients") or []) if x != SYSTEM] or [g["fee_recipient"]]
    buybacks = [x for x in (g.get("buyback_fee_recipients") or []) if x != SYSTEM]
    if not recips:
        raise s.RpcError("pump Global has no fee recipients (IDL out of date?)")
    if not buybacks:
        raise s.RpcError("pump Global has no buyback fee recipients (IDL out of date?)")
    return recips, buybacks


def _trade_accounts(user: str, mint: str, creator: str, quote: Q.Quote, mayhem: bool,
                    bb: str | None = None) -> list:
    """The 27 accounts shared by buy_v2 and buy_exact_quote_in_v2 (pump docs, instructions/BUY.md)."""
    recips, buybacks = fee_recipients(mayhem)
    fee_r = random.choice(recips)
    bb = bb or random.choice(buybacks)
    curve = s.bonding_curve_pda(mint)
    vault = s.creator_vault_pda(creator)
    uva = s.pda([b"user_volume_accumulator", s.pk(user)], s.PUMP)
    W, QP = quote.mint, quote.token_program
    return [
        (GLOBAL, False, False), (mint, False, False), (W, False, False), (TOKEN22, False, False),
        (QP, False, False), (s.ATA_PROGRAM, False, False),
        (fee_r, False, True), (ata(fee_r, W, QP), False, True),
        (bb, False, True), (ata(bb, W, QP), False, True),
        (curve, False, True), (ata(curve, mint, TOKEN22), False, True), (ata(curve, W, QP), False, True),
        (user, True, True), (ata(user, mint, TOKEN22), False, True), (ata(user, W, QP), False, True),
        (vault, False, True), (ata(vault, W, QP), False, True),
        (s.sharing_config_pda(mint), False, False), (GLOBAL_VOL, False, False),
        (uva, False, True), (ata(uva, W, QP), False, True),
        (FEE_CONFIG, False, False), (s.PUMP_FEES, False, False), (SYSTEM, False, False),
        (EVT, False, False), (s.PUMP, False, False)]


def buy_v2_ix(user: str, mint: str, amount: int, max_sol_cost: int, creator: str | None = None,
              quote: Q.Quote | None = None, mayhem: bool = False, bb: str | None = None) -> Instruction:
    """Buy exactly `amount` base tokens, paying at most `max_sol_cost` quote units (lamports for SOL)."""
    accts = _trade_accounts(user, mint, creator or user, quote or Q.SOL, mayhem, bb=bb)
    data = BUY_V2 + amount.to_bytes(8, "little") + max_sol_cost.to_bytes(8, "little")
    return Instruction(P(s.PUMP), data, _metas(accts))


def buy_exact_quote_in_v2_ix(user: str, mint: str, spend: int, min_tokens_out: int, creator: str | None = None,
                             quote: Q.Quote | None = None, mayhem: bool = False,
                             bb: str | None = None) -> Instruction:
    """Spend exactly `spend` quote units (fees included); fail if fewer than `min_tokens_out` come back."""
    accts = _trade_accounts(user, mint, creator or user, quote or Q.SOL, mayhem, bb=bb)
    data = BUY_EXACT_QUOTE_IN_V2 + spend.to_bytes(8, "little") + min_tokens_out.to_bytes(8, "little") + bytes([0])
    return Instruction(P(s.PUMP), data, _metas(accts))


# ---- curve math (first buy on a fresh curve) ---------------------------------------------------
def first_buy_quote(sol_lamports: int) -> dict:
    """Tokens out for a dev buy of `sol_lamports` total spend on a brand-new SOL curve."""
    g = global_state()
    vs = int(g["initial_virtual_sol_reserves"])
    vt = int(g["initial_virtual_token_reserves"])
    real_t = int(g["initial_real_token_reserves"])
    # First-tier fees at 0 market cap as observed in simulation: protocol 95 bps + creator 30 bps.
    # Override with LAUNCHER_FIRST_BUY_FEE_BPS if pump changes its fee tiers.
    fee_bps = FIRST_BUY_FEE_BPS
    net = sol_lamports * 10_000 // (10_000 + fee_bps)
    out = vt - (vs * vt) // (vs + net)
    out = out * 998 // 1000  # 0.2% headroom so rounding never trips TooMuchSolRequired (6002)
    out = min(out, real_t)
    return {"tokens": int(out), "net_sol": net, "fee_bps": fee_bps,
            "pct_supply": out / int(g["token_total_supply"]) * 100}


def quote_buy_estimate(spend_units: int, virtual_quote_reserves: int, creator_fee_bps: int = 0,
                       slippage_bps: int | None = None, g: dict | None = None) -> dict:
    """Estimate for a first buy that spends `spend_units` of a non-SOL quote on a brand-new curve.

    Same constant product as a SOL curve, with the quote's starting virtual reserves. Fees are
    estimated as the protocol fee + the creator fee (custom rate, or the 30 bps first tier). The
    instruction used (buy_exact_quote_in_v2) spends the exact amount, so an estimate that is a
    little off only moves min_tokens_out, which carries `slippage_bps` of headroom.
    """
    g = g or global_state()
    slippage_bps = QUOTE_BUY_SLIPPAGE_BPS if slippage_bps is None else slippage_bps
    vt = int(g["initial_virtual_token_reserves"])
    real_t = int(g["initial_real_token_reserves"])
    fee_bps = int(g.get("fee_basis_points") or 95) + (int(creator_fee_bps) or max(FIRST_BUY_FEE_BPS - 95, 0))
    net = spend_units * 10_000 // (10_000 + fee_bps)
    vq = int(virtual_quote_reserves)
    out = min(vt - (vq * vt) // (vq + net), real_t)
    return {"tokens": int(out), "min_tokens_out": int(out * (10_000 - slippage_bps) // 10_000), "fee_bps": fee_bps,
            "pct_supply": out / int(g["token_total_supply"]) * 100}


def max_dev_buy_pct() -> float:
    """LAUNCHER_MAX_DEV_BUY (SOL) expressed as a share of supply, so the cap also binds non-SOL pairs."""
    return first_buy_quote(int(config.MAX_DEV_BUY * 1e9))["pct_supply"] / 0.998


# ---- tx (v1 wire format, as pump.fun sends it) -----------------------------------------------
# Derived from real pump.fun creates and verified by signature check:
#   0x81 | header(3) | config_mask u32 | blockhash(32) | n_ix u8 | n_keys u8 | keys(32*n)
#   | config values (u32 per mask bit: bit0+1 = priority fee u64 LAMPORTS total, bit2 = CU limit,
#     bit3 = loaded-accounts-data-size limit) | ix headers (u8 prog, u8 n_accts, u16 data_len)
#   | ix payloads (account idx bytes, data) | signatures(64*n)   <- signatures LAST
# Signatures sign every byte before them (version byte included). v1 needs no ComputeBudget ixs
# and allows > 1232 bytes (create_v2 + buy_v2 is ~1.6 KB, which a v0 tx cannot carry).
LOADED_DATA_LIMIT = 64 * 1024 * 1024


class TxV1:
    def __init__(self, msg: bytes, n_sig: int, signer_keys: list[str], account_keys: list[str] | None = None):
        self.msg = msg
        self.n_sig = n_sig
        self.signer_keys = signer_keys
        self.account_keys = account_keys or list(signer_keys)
        self.sigs: list[bytes] = [bytes(64)] * n_sig

    def sign(self, kps: list[Keypair]) -> None:
        by = {str(k.pubkey()): k for k in kps}
        for i, pub in enumerate(self.signer_keys):
            if pub not in by:
                raise ValueError(f"missing signer {pub}")
            self.sigs[i] = bytes(by[pub].sign_message(self.msg))

    def __bytes__(self) -> bytes:
        return self.msg + b"".join(self.sigs)

    @property
    def signed(self) -> bool:
        return all(sig != bytes(64) for sig in self.sigs)

    @property
    def signature(self) -> str:
        return str(Signature.from_bytes(self.sigs[0]))


def compile_v1(payer: str, ixs: list[Instruction], blockhash: str, priority_lamports: int, cu_limit: int) -> TxV1:
    m = MessageV0.try_compile(P(payer), ixs, [], Hash.from_string(blockhash))
    h = m.header
    keys = [bytes(k) for k in m.account_keys]
    if len(keys) > 255 or len(m.instructions) > 255:
        raise ValueError("too many keys/instructions")
    out = bytearray([0x81, h.num_required_signatures, h.num_readonly_signed_accounts, h.num_readonly_unsigned_accounts])
    out += struct.pack("<I", 0b1111)
    out += bytes(Hash.from_string(blockhash))
    out += bytes([len(m.instructions), len(keys)])
    out += b"".join(keys)
    out += struct.pack("<IIII", priority_lamports & 0xFFFFFFFF, priority_lamports >> 32, cu_limit, LOADED_DATA_LIMIT)
    for ci in m.instructions:
        out += struct.pack("<BBH", ci.program_id_index, len(bytes(ci.accounts)), len(bytes(ci.data)))
    for ci in m.instructions:
        out += bytes(ci.accounts) + bytes(ci.data)
    signers = [str(k) for k in m.account_keys[:h.num_required_signatures]]
    return TxV1(bytes(out), h.num_required_signatures, signers, [str(k) for k in m.account_keys])


def latest_blockhash() -> str:
    return rpc.call("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"]


def build(user: str, mint_kp: Keypair, name: str, symbol: str, uri: str, dev_buy_sol: float,
          priority_sol: float, cu_limit: int, user_kp: Keypair | None = None,
          blockhash: str | None = None, opts: CreateOpts | None = None, probe: dict | None = None,
          extra_atas: list[tuple[str, str, str]] | None = None) -> tuple[TxV1, dict]:
    """Returns (tx, info). The tx is signed only if user_kp is given.

    dev_buy_sol is in the PAIR's asset: SOL for a SOL pair, quote tokens (UI units) otherwise.
    Pass blockhash=OFFLINE_BLOCKHASH (with dev_buy_sol=0) to build without any RPC call.
    probe: {"creator", "virtual_quote_reserves", "buyback_recipient"} read before the build; needed
    for a dev buy on a pump-coin pair (starting reserves are set by the program) or on a
    holder-rewards coin (the program records its own creator address). extra_atas: (owner, mint,
    token_program) accounts to create idempotently before the buy.
    """
    o = opts or CreateOpts()
    q = o.quote
    mint = str(mint_kp.pubkey())
    ixs = [create_v2_ix(user, mint, name, symbol, uri, creator=o.creator, mayhem=o.mayhem, cashback=o.cashback,
                        creator_fee_bps=o.creator_fee_bps, holder_reward=o.holder_reward,
                        quote=None if q.is_sol else q)]
    label = "pump.create_v2 (disc d6904cec5f8b31b4)"
    if not q.is_sol:
        label += f", pair {q.symbol} ({q.source}, {len(q.remaining_accounts(mint))} remaining accounts)"
    info: dict = {"mint": mint, "bonding_curve": s.bonding_curve_pda(mint), "dev_buy_sol": dev_buy_sol,
                  "instructions": [label], "pair": q.public(), "options": o.public()}
    creator = (probe or {}).get("creator") or o.creator or user
    if dev_buy_sol and dev_buy_sol > 0 and q.is_sol:
        lam = int(round(dev_buy_sol * 1e9))
        qt = first_buy_quote(lam)
        ixs.append(ata_idempotent_ix(user, user, mint, TOKEN22))
        ixs.append(buy_v2_ix(user, mint, qt["tokens"], lam, creator=creator, mayhem=o.mayhem))
        info["instructions"] += ["AssociatedToken.CreateIdempotent (Token-2022 ATA)",
                                 "pump.buy_v2 (disc b817ee61677bd33d, SOL quote)"]
        info["dev_buy"] = {"tokens": qt["tokens"], "ui_tokens": qt["tokens"] / 1e6, "max_sol_cost": lam / 1e9,
                           "pct_supply": round(qt["pct_supply"], 3), "asset": "SOL"}
    elif dev_buy_sol and dev_buy_sol > 0:
        vqr = (probe or {}).get("virtual_quote_reserves") or q.initial_virtual_quote_reserves
        if not vqr:
            raise ValueError("a dev buy on this pair needs the starting reserves from a create-only simulation")
        spend = q.units(dev_buy_sol)
        est = quote_buy_estimate(spend, vqr, o.creator_fee_bps if q.custom_pair else 0)
        ixs.append(ata_idempotent_ix(user, user, mint, TOKEN22))
        info["instructions"].append("AssociatedToken.CreateIdempotent (Token-2022 ATA)")
        for owner, m, prog in extra_atas or []:
            ixs.append(ata_idempotent_ix(user, owner, m, prog))
            info["instructions"].append(f"AssociatedToken.CreateIdempotent ({q.symbol} account of {owner[:6]}...)")
        ixs.append(buy_exact_quote_in_v2_ix(user, mint, spend, est["min_tokens_out"], creator=creator, quote=q,
                                            mayhem=o.mayhem, bb=(probe or {}).get("buyback_recipient")))
        info["instructions"].append(f"pump.buy_exact_quote_in_v2 (disc c2ab1c46684d5b2f, {q.symbol} quote)")
        info["dev_buy"] = {"tokens": est["tokens"], "ui_tokens": est["tokens"] / 1e6, "asset": q.symbol,
                           "spend": dev_buy_sol, "spend_units": spend, "min_tokens_out": est["min_tokens_out"],
                           "pct_supply": round(est["pct_supply"], 3), "virtual_quote_reserves": int(vqr),
                           "fee_bps_estimate": est["fee_bps"]}
    fee_cfg = fees.settings()
    if fee_cfg["enabled"]:  # optional hook, off unless both env values are set (see fees.py)
        ixs += fees.fee_instructions(user)
        info["instructions"].append(f"System.Transfer fee hook: {fee_cfg['lamports']} lamports -> {fee_cfg['recipient']}")
    info["fee_hook"] = fee_cfg
    bh = blockhash or latest_blockhash()
    prio = int(round(priority_sol * 1e9))
    tx = compile_v1(user, ixs, bh, prio, cu_limit)
    if user_kp is not None:
        tx.sign([user_kp, mint_kp])
    info["tx_version"] = 1
    info["tx_bytes"] = len(bytes(tx))
    info["priority_fee_sol"] = prio / 1e9
    info["base_fee_sol"] = 5000 * tx.n_sig / 1e9
    info["cu_limit"] = cu_limit
    return tx, info


def sim_events(sim_value: dict, keys: list[str]) -> list[dict]:
    """Pump events from a simulateTransaction result (innerInstructions: true). Read-only helper."""
    out = []
    idl = s.IDLS[s.PUMP]
    for grp in sim_value.get("innerInstructions") or []:
        for ix in grp.get("instructions", []):
            data = ix.get("data")
            if not data:
                continue
            idx = ix.get("programIdIndex")
            prog = ix.get("programId") or (keys[idx] if idx is not None and idx < len(keys) else None)
            if prog != s.PUMP:
                continue
            try:
                b = base58.b58decode(data)
            except ValueError:
                continue
            if b[:8] != s.EVENT_IX_TAG:
                continue
            name = idl.events.get(b[8:16])
            if name:
                v, _ = idl.decode_type(name, b, 16)
                out.append({"event": name, **v})
    return out


def simulate(tx: TxV1, watch: list[str]) -> dict:
    """simulateTransaction only: read-only, signatures not verified, nothing is broadcast."""
    v = rpc.call("simulateTransaction", [base64.b64encode(bytes(tx)).decode(), {
        "encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True, "commitment": "confirmed",
        "innerInstructions": True, "accounts": {"encoding": "base64", "addresses": watch}}])["value"]
    post = [(a or {}).get("lamports") for a in (v.get("accounts") or [])]
    try:
        events = sim_events(v, tx.account_keys)
    except Exception:  # noqa: BLE001  (events are a convenience; never fail a simulation over them)
        events = []
    return {"ok": v.get("err") is None, "err": v.get("err"), "logs": v.get("logs") or [],
            "units": v.get("unitsConsumed"), "post_lamports": post, "events": events,
            "post_accounts": v.get("accounts") or []}


def balance(pub: str) -> int:
    return int(rpc.call("getBalance", [pub, {"commitment": "confirmed"}])["value"])


UNCONFIRMED = "Not confirmed yet. "


def unconfirmed(sig: str, detail: str | None) -> str:
    """The error text for a send whose outcome is not known. A signed transaction can land for about
    a minute or more after it was sent, so "not seen" is not "failed"."""
    return (f"{UNCONFIRMED}It may still land. Do not send again until you have looked it up: https://solscan.io/tx/{sig}"
            + (f" (last error: {detail})" if detail else ""))


def is_unconfirmed(error: str | None) -> bool:
    return bool(error) and error.startswith(UNCONFIRMED)


def outcome(ok: bool, error: str | None) -> str:
    return "OK" if ok else str(error) if is_unconfirmed(error) else "FAILED " + str(error)


def send_and_confirm(tx: TxV1, timeout: float = 25) -> tuple[bool, str, str | None]:
    """Broadcasts. Only reachable from the confirmed send paths in create.py. Never raises after the
    first broadcast: the result is landed, failed on chain, or unconfirmed (see is_unconfirmed)."""
    if not tx.signed:
        raise ValueError("refusing to send an unsigned transaction")
    raw = base64.b64encode(bytes(tx)).decode()
    sig = tx.signature
    t_end = time.time() + timeout
    err = None
    while time.time() < t_end:
        try:
            rpc.call("sendTransaction", [raw, {"encoding": "base64", "skipPreflight": True, "maxRetries": 0}], retries=1)
        except Exception as e:  # noqa: BLE001
            err = str(e)
        for _ in range(6):
            time.sleep(0.3)
            try:
                st = rpc.call("getSignatureStatuses", [[sig]])["value"][0]
            except Exception as e:  # noqa: BLE001  the transaction may be out: keep looking
                err = str(e)
                continue
            if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
                return st.get("err") is None, sig, (json.dumps(st.get("err")) if st.get("err") else None)
    return False, sig, unconfirmed(sig, err)
