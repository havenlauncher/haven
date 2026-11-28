"""pumptx.py: build a pump.fun create_v2 (+ optional dev buy_v2) transaction natively with solders.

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

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature

from . import config, fees
from . import solrpc as s

P = Pubkey.from_string
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SYSTEM = "11111111111111111111111111111111"
MAYHEM = "MAyhSmzXzV1pTf7LsNkrNwkWKTo4ougAJ1PPg47MD4e"

CREATE_V2 = bytes([214, 144, 76, 236, 95, 139, 49, 180])
BUY_V2 = bytes([184, 23, 238, 97, 103, 197, 211, 61])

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


# ---- instructions ----------------------------------------------------------------------------
def create_v2_ix(user: str, mint: str, name: str, symbol: str, uri: str) -> Instruction:
    curve = s.bonding_curve_pda(mint)
    accts = [
        (mint, True, True), (MINT_AUTH, False, False), (curve, False, True),
        (ata(curve, mint, TOKEN22), False, True), (GLOBAL, False, False), (user, True, True),
        (SYSTEM, False, False), (TOKEN22, False, False), (s.ATA_PROGRAM, False, False),
        (MAYHEM, False, True), (MAYHEM_GLOBAL_PARAMS, False, False), (MAYHEM_SOL_VAULT, False, True),
        (s.pda([b"mayhem-state", s.pk(mint)], MAYHEM), False, True),
        (ata(MAYHEM_SOL_VAULT, mint, TOKEN22), False, True),
        (EVT, False, False), (s.PUMP, False, False)]
    # args: name, symbol, uri, creator, is_mayhem_mode=false, is_cashback_enabled=OptionBool(false),
    #       creator_fee_bps=OptionU64(0 -> protocol default), is_holder_reward=OptionBool(false)
    # 11 trailing bytes exactly as pump.fun's own non-mayhem creates encode them.
    data = (CREATE_V2 + _str(name) + _str(symbol) + _str(uri) + s.pk(user)
            + bytes([0]) + bytes([0]) + (0).to_bytes(8, "little") + bytes([0]))
    return Instruction(P(s.PUMP), data, [AccountMeta(P(a), sg, w) for a, sg, w in accts])


def ata_idempotent_ix(payer: str, owner: str, mint: str, prog: str) -> Instruction:
    accts = [(payer, True, True), (ata(owner, mint, prog), False, True), (owner, False, False),
             (mint, False, False), (SYSTEM, False, False), (prog, False, False)]
    return Instruction(P(s.ATA_PROGRAM), bytes([1]), [AccountMeta(P(a), sg, w) for a, sg, w in accts])


def buy_v2_ix(user: str, mint: str, amount: int, max_sol_cost: int) -> Instruction:
    g = global_state()
    fee_recips = [x for x in (g.get("fee_recipients") or []) if x != SYSTEM] or [g["fee_recipient"]]
    buybacks = [x for x in (g.get("buyback_fee_recipients") or []) if x != SYSTEM]
    if not buybacks:
        raise s.RpcError("pump Global has no buyback fee recipients (IDL out of date?)")
    fee_r = random.choice(fee_recips)
    bb = random.choice(buybacks)
    curve = s.bonding_curve_pda(mint)
    vault = s.creator_vault_pda(user)
    uva = s.pda([b"user_volume_accumulator", s.pk(user)], s.PUMP)
    W = s.WSOL
    accts = [
        (GLOBAL, False, False), (mint, False, False), (W, False, False), (TOKEN22, False, False),
        (TOKEN, False, False), (s.ATA_PROGRAM, False, False),
        (fee_r, False, True), (ata(fee_r, W, TOKEN), False, True),
        (bb, False, True), (ata(bb, W, TOKEN), False, True),
        (curve, False, True), (ata(curve, mint, TOKEN22), False, True), (ata(curve, W, TOKEN), False, True),
        (user, True, True), (ata(user, mint, TOKEN22), False, True), (ata(user, W, TOKEN), False, True),
        (vault, False, True), (ata(vault, W, TOKEN), False, True),
        (s.sharing_config_pda(mint), False, False), (GLOBAL_VOL, False, False),
        (uva, False, True), (ata(uva, W, TOKEN), False, True),
        (FEE_CONFIG, False, False), (s.PUMP_FEES, False, False), (SYSTEM, False, False),
        (EVT, False, False), (s.PUMP, False, False)]
    data = BUY_V2 + amount.to_bytes(8, "little") + max_sol_cost.to_bytes(8, "little")
    return Instruction(P(s.PUMP), data, [AccountMeta(P(a), sg, w) for a, sg, w in accts])


# ---- curve math (first buy on a fresh curve) ---------------------------------------------------
def first_buy_quote(sol_lamports: int) -> dict:
    """Tokens out for a dev buy of `sol_lamports` total spend on a brand-new curve."""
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
    def __init__(self, msg: bytes, n_sig: int, signer_keys: list[str]):
        self.msg = msg
        self.n_sig = n_sig
        self.signer_keys = signer_keys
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
    return TxV1(bytes(out), h.num_required_signatures, signers)


def latest_blockhash() -> str:
    return rpc.call("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"]


def build(user: str, mint_kp: Keypair, name: str, symbol: str, uri: str, dev_buy_sol: float,
          priority_sol: float, cu_limit: int, user_kp: Keypair | None = None,
          blockhash: str | None = None) -> tuple[TxV1, dict]:
    """Returns (tx, info). The tx is signed only if user_kp is given.

    Pass blockhash=OFFLINE_BLOCKHASH (with dev_buy_sol=0) to build without any RPC call.
    """
    mint = str(mint_kp.pubkey())
    ixs = [create_v2_ix(user, mint, name, symbol, uri)]
    info: dict = {"mint": mint, "bonding_curve": s.bonding_curve_pda(mint), "dev_buy_sol": dev_buy_sol,
                  "instructions": ["pump.create_v2 (disc d6904cec5f8b31b4)"]}
    if dev_buy_sol and dev_buy_sol > 0:
        lam = int(round(dev_buy_sol * 1e9))
        q = first_buy_quote(lam)
        ixs.append(ata_idempotent_ix(user, user, mint, TOKEN22))
        ixs.append(buy_v2_ix(user, mint, q["tokens"], lam))
        info["instructions"] += ["AssociatedToken.CreateIdempotent (Token-2022 ATA)",
                                 "pump.buy_v2 (disc b817ee61677bd33d, SOL quote)"]
        info["dev_buy"] = {"tokens": q["tokens"], "ui_tokens": q["tokens"] / 1e6, "max_sol_cost": lam / 1e9,
                           "pct_supply": round(q["pct_supply"], 3)}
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


def simulate(tx: TxV1, watch: list[str]) -> dict:
    """simulateTransaction only: read-only, signatures not verified, nothing is broadcast."""
    v = rpc.call("simulateTransaction", [base64.b64encode(bytes(tx)).decode(), {
        "encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True, "commitment": "confirmed",
        "accounts": {"encoding": "base64", "addresses": watch}}])["value"]
    post = [(a or {}).get("lamports") for a in (v.get("accounts") or [])]
    return {"ok": v.get("err") is None, "err": v.get("err"), "logs": v.get("logs") or [],
            "units": v.get("unitsConsumed"), "post_lamports": post}


def balance(pub: str) -> int:
    return int(rpc.call("getBalance", [pub, {"commitment": "confirmed"}])["value"])


def send_and_confirm(tx: TxV1, timeout: float = 25) -> tuple[bool, str, str | None]:
    """Broadcasts. Only reachable from the confirmed send paths in create.py."""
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
            st = rpc.call("getSignatureStatuses", [[sig]])["value"][0]
            if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
                return st.get("err") is None, sig, (json.dumps(st.get("err")) if st.get("err") else None)
    return False, sig, err or "not confirmed before timeout"
