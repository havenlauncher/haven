"""quotes.py: which asset a new coin is paired with (its quote mint), and the accounts that needs.

pump.fun's create_v2 takes the pair as *remaining accounts* after its 16 fixed ones. There is no
separate create instruction and no extra argument. Four cases, all read from chain, none hard-coded:

  SOL         no remaining accounts (default).
  USDC        Global.whitelisted_quote_mints. 3 accounts: quote mint, the curve's quote token
              account, the quote token program.
  listed      a mint in the pump QuoteControl account (tokenized stocks, majors, selected coins).
              Same 3 accounts + the quote-control PDA.
  pump coin   any other pump.fun coin that is not in mayhem mode and whose chain ends in SOL or a
              listed mint. Same 4 accounts + the quote coin's bonding curve, + its PumpSwap pool and
              the pool's two vaults if it has migrated, + one such group per coin below it.

Source: pump-fun/pump-public-docs, docs/instructions/COIN_CREATION.md and
CREATE_WITH_PUMP_COIN_QUOTE.md, checked against real mainnet creates (see docs/PAIRINGS.md).

Everything here is read-only. Symbols are a convenience only: a symbol is resolved through the
bundled snapshot and then the mint is re-checked against the live on-chain list, and a symbol that
maps to more than one mint is refused. The mint address is the identity, never the symbol.
"""
from __future__ import annotations

import json
import os
import struct
import threading
import time
from dataclasses import dataclass, field

from . import solrpc as s

PUMP_AMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
METAPLEX = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
DEFAULT_PK = "11111111111111111111111111111111"
QUOTE_CONTROL = s.pda([b"quote-control"], s.PUMP)
PROGRAM_MAX_DEPTH = 5
SNAPSHOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "quote_mints.json")

Meta = tuple[str, bool, bool]  # (address, is_signer, is_writable)


class QuoteError(ValueError):
    pass


@dataclass
class Quote:
    mint: str                       # wrapped SOL for the default pair
    symbol: str
    decimals: int
    token_program: str
    source: str                     # "sol" | "usdc" | "listed" | "pump-coin"
    initial_virtual_quote_reserves: int | None = None   # None for pump coins: set by the program at create
    depth: int = 0                  # depth the NEW coin will have
    chain: list[str] = field(default_factory=list)      # pump coins below the new coin, nearest first
    notes: list[str] = field(default_factory=list)
    _remaining: list[Meta] = field(default_factory=list)

    @property
    def is_sol(self) -> bool:
        return self.source == "sol"

    @property
    def custom_pair(self) -> bool:
        """True for pairs where creator_fee_bps is settable (anything but SOL and USDC)."""
        return self.source in ("listed", "pump-coin")

    def remaining_accounts(self, new_mint: str) -> list[Meta]:
        """create_v2 remaining accounts for a new coin `new_mint` on this pair."""
        if self.is_sol:
            return []
        curve = s.bonding_curve_pda(new_mint)
        out: list[Meta] = [(self.mint, False, False), (ata(curve, self.mint, self.token_program), False, True),
                           (self.token_program, False, False)]
        return out + list(self._remaining)

    def ui(self, units: int) -> float:
        return units / 10 ** self.decimals

    def units(self, amount: float) -> int:
        return int(round(float(amount) * 10 ** self.decimals))

    def public(self) -> dict:
        return {"mint": self.mint, "symbol": self.symbol, "decimals": self.decimals, "source": self.source,
                "token_program": self.token_program, "depth": self.depth, "chain": self.chain,
                "initial_virtual_quote_reserves": self.initial_virtual_quote_reserves, "notes": self.notes}


SOL = Quote(mint=s.WSOL, symbol="SOL", decimals=9, token_program=TOKEN, source="sol")


def ata(owner: str, mint: str, prog: str) -> str:
    return s.pda([s.pk(owner), s.pk(prog), s.pk(mint)], s.ATA_PROGRAM)


def pool_authority_pda(mint: str) -> str:
    return s.pda([b"pool-authority", s.pk(mint)], s.PUMP)


def canonical_pool_pda(mint: str, quote_mint: str) -> str:
    """PumpSwap pool a pump coin migrates to: index 0, created by the pump pool-authority PDA."""
    return s.pda([b"pool", struct.pack("<H", 0), s.pk(pool_authority_pda(mint)), s.pk(mint), s.pk(quote_mint)],
                 PUMP_AMM)


def decode_pool(data: bytes) -> dict:
    """PumpSwap Pool: disc(8) bump(1) index(2) creator base_mint quote_mint lp_mint base_vault quote_vault
    lp_supply(8) coin_creator. Older accounts stop before coin_creator."""
    if len(data) < 211:
        raise QuoteError("not a PumpSwap pool account")
    o = 11
    f = {}
    for name in ("creator", "base_mint", "quote_mint", "lp_mint", "pool_base_token_account",
                 "pool_quote_token_account"):
        f[name] = str(s.Pubkey.from_bytes(data[o:o + 32]))
        o += 32
    f["lp_supply"] = int.from_bytes(data[o:o + 8], "little")
    o += 8
    f["coin_creator"] = str(s.Pubkey.from_bytes(data[o:o + 32])) if len(data) >= o + 32 else DEFAULT_PK
    return f


# ---- mint facts (token program, decimals, symbol) --------------------------------------------
def _token2022_symbol(data: bytes) -> str | None:
    """Symbol from a Token-2022 mint's TokenMetadata extension (TLV type 19), if present."""
    o = 166
    while o + 4 <= len(data):
        typ, ln = struct.unpack_from("<HH", data, o)
        o += 4
        if typ == 0 and ln == 0:
            return None
        if typ == 19:
            try:
                p = o + 64
                n = struct.unpack_from("<I", data, p)[0]
                p += 4 + n
                n = struct.unpack_from("<I", data, p)[0]
                return data[p + 4:p + 4 + n].decode("utf-8", "replace").strip("\x00 ").strip() or None
            except struct.error:
                return None
        o += ln
    return None


def _metaplex_symbol(data: bytes) -> str | None:
    try:
        o = 65
        n = struct.unpack_from("<I", data, o)[0]
        o += 4 + n
        n = struct.unpack_from("<I", data, o)[0]
        return data[o + 4:o + 4 + n].decode("utf-8", "replace").strip("\x00 ").strip() or None
    except struct.error:
        return None


def mint_facts(rpc: s.Rpc, mints: list[str]) -> dict[str, dict]:
    """mint -> {token_program, decimals, symbol}. Raises QuoteError for anything that is not a mint."""
    metas = [s.pda([b"metadata", s.pk(METAPLEX), s.pk(m)], METAPLEX) for m in mints]
    accs = rpc.accounts(mints + metas)
    out: dict[str, dict] = {}
    for i, m in enumerate(mints):
        a, md = accs[i], accs[len(mints) + i]
        if not a or a["owner"] not in (TOKEN, TOKEN22) or len(a["data"]) < 82:
            raise QuoteError(f"{m} is not a token mint on this RPC endpoint")
        sym = (_token2022_symbol(a["data"]) if a["owner"] == TOKEN22 else None) or (
            _metaplex_symbol(md["data"]) if md and md["owner"] == METAPLEX else None)
        out[m] = {"token_program": a["owner"], "decimals": a["data"][44], "symbol": sym or m[:4] + "…"}
    return out


# ---- on-chain lists (cached) -------------------------------------------------------------------
_cache: dict = {}
_lock = threading.Lock()


def listed(rpc: s.Rpc, global_state: dict, ttl: float = 300) -> dict[str, dict]:
    """mint -> {source, initial_virtual_quote_reserves} for every mint pump lists as a quote today."""
    with _lock:
        hit = _cache.get("listed")
        if hit and time.time() - hit[1] < ttl:
            return hit[0]
    out: dict[str, dict] = {}
    for m in global_state.get("whitelisted_quote_mints") or []:
        if m != DEFAULT_PK:
            out[m] = {"source": "usdc", "initial_virtual_quote_reserves": int(global_state["initial_virtual_quote_reserves"])}
    acc = rpc.account(QUOTE_CONTROL)
    if acc:
        _, qc = s.decode_account(acc["owner"], acc["data"])
        for row in qc.get("mints") or []:
            out.setdefault(row["mint"], {"source": "listed",
                                         "initial_virtual_quote_reserves": int(row["initial_virtual_quote_reserves"])})
    with _lock:
        _cache["listed"] = (out, time.time())
    return out


def snapshot() -> dict:
    """Bundled symbol snapshot: {"taken_at", "mints": [{mint, symbol, decimals, token_program, source}]}."""
    try:
        with open(SNAPSHOT, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"taken_at": None, "mints": []}


def build_snapshot(rpc: s.Rpc, global_state: dict) -> dict:
    """Read every listed mint's symbol/decimals from chain. Used by `python -m launcher quotes --refresh`."""
    lst = listed(rpc, global_state, ttl=0)
    facts = mint_facts(rpc, list(lst))
    rows = [{"mint": m, "symbol": facts[m]["symbol"], "decimals": facts[m]["decimals"],
             "token_program": facts[m]["token_program"], "source": v["source"],
             "initial_virtual_quote_reserves": v["initial_virtual_quote_reserves"]} for m, v in lst.items()]
    return {"taken_at": int(time.time()), "quote_control": QUOTE_CONTROL, "mints": rows}


def symbol_to_mint(symbol: str) -> str:
    want = symbol.strip().lstrip("$").upper()
    hits = sorted({r["mint"] for r in snapshot()["mints"] if (r.get("symbol") or "").strip().lstrip("$").upper() == want})
    if not hits:
        raise QuoteError(f'unknown quote symbol "{symbol}": pass the mint address, or see `python -m launcher quotes`')
    if len(hits) > 1:
        raise QuoteError(f'quote symbol "{symbol}" matches {len(hits)} listed mints ({", ".join(hits)}): pass the mint address')
    return hits[0]


# ---- resolve -----------------------------------------------------------------------------------
def _curve(rpc: s.Rpc, mint: str) -> dict | None:
    acc = rpc.account(s.bonding_curve_pda(mint))
    if not acc or acc["owner"] != s.PUMP:
        return None
    name, v = s.decode_account(acc["owner"], acc["data"])
    return v if name == "BondingCurve" else None


def _coin_group(rpc: s.Rpc, mint: str, curve: dict) -> tuple[list[Meta], str]:
    """Accounts for one pump coin on the quote chain: its curve, plus pool + vaults if migrated."""
    group: list[Meta] = [(s.bonding_curve_pda(mint), False, False)]
    if not curve.get("complete"):
        return group, "on its bonding curve"
    qm = curve.get("quote_mint") or DEFAULT_PK
    pool_addr = canonical_pool_pda(mint, s.WSOL if qm == DEFAULT_PK else qm)
    acc = rpc.account(pool_addr)
    if not acc or acc["owner"] != PUMP_AMM:
        raise QuoteError(f"{mint} has a complete bonding curve but no PumpSwap pool yet "
                         "(QuoteCurveAwaitingMigration): retry after it migrates")
    pool = decode_pool(acc["data"])
    group += [(pool_addr, False, False), (pool["pool_base_token_account"], False, False),
              (pool["pool_quote_token_account"], False, False)]
    return group, "migrated to PumpSwap"


def resolve(spec: str | None, rpc: s.Rpc, global_state: dict) -> Quote:
    """SOL (default), a symbol from the listed set, or any mint address. Reads chain; sends nothing."""
    spec = (spec or "").strip()
    if not spec or spec.upper() in ("SOL", "WSOL") or spec in (s.WSOL, DEFAULT_PK):
        return SOL
    mint = spec if s.is_valid_pubkey(spec) and len(spec) >= 32 else symbol_to_mint(spec)
    facts = mint_facts(rpc, [mint])[mint]
    lst = listed(rpc, global_state)
    if mint in lst:
        row = lst[mint]
        rem: list[Meta] = [] if row["source"] == "usdc" else [(QUOTE_CONTROL, False, False)]
        return Quote(mint=mint, symbol=facts["symbol"], decimals=facts["decimals"], token_program=facts["token_program"],
                     source=row["source"], initial_virtual_quote_reserves=row["initial_virtual_quote_reserves"],
                     depth=0, _remaining=rem,
                     notes=[f"listed by pump.fun as a quote mint ({row['source']})"])
    # ---- a pump coin as the quote ----
    curve = _curve(rpc, mint)
    if curve is None:
        raise QuoteError(f"{mint} ({facts['symbol']}) is neither a pump.fun-listed quote mint nor a pump.fun coin: "
                         "it cannot be used as a pair (UnsupportedQuoteMint)")
    if curve.get("is_mayhem_mode"):
        raise QuoteError(f"{mint} is a mayhem-mode coin and cannot be a quote (QuoteBondingCurveNotEligible)")
    max_depth = min(int(global_state.get("max_curve_depth") or 0), PROGRAM_MAX_DEPTH)
    new_depth = int(curve.get("depth") or 0) + 1
    if new_depth > max_depth:
        raise QuoteError(f"pairing with {mint} would give depth {new_depth}; pump.fun allows {max_depth} "
                         "(CurveDepthExceeded)")
    rem = [(QUOTE_CONTROL, False, False)]
    chain, notes = [mint], []
    cur_mint, cur = mint, curve
    while True:
        group, where = _coin_group(rpc, cur_mint, cur)
        rem += group
        notes.append(f"{cur_mint[:6]}… is {where}")
        if int(cur.get("depth") or 0) == 0:
            bottom = cur.get("quote_mint") or DEFAULT_PK
            if bottom != DEFAULT_PK and bottom not in lst:
                raise QuoteError(f"the bottom of {mint}'s chain is paired with an unlisted mint {bottom} "
                                 "(QuoteBondingCurveNotEligible)")
            notes.append("chain ends in " + ("SOL" if bottom == DEFAULT_PK else f"listed mint {bottom[:6]}…"))
            break
        cur_mint = cur["quote_mint"]
        nxt = _curve(rpc, cur_mint)
        if nxt is None:
            raise QuoteError(f"cannot read the bonding curve of {cur_mint} on the quote chain")
        if nxt.get("is_mayhem_mode"):
            raise QuoteError(f"{cur_mint} on the quote chain is a mayhem-mode coin (QuoteBondingCurveNotEligible)")
        cur = nxt
        chain.append(cur_mint)
        if len(chain) > PROGRAM_MAX_DEPTH + 1:
            raise QuoteError("quote chain is longer than the program allows")
    return Quote(mint=mint, symbol=facts["symbol"], decimals=facts["decimals"], token_program=facts["token_program"],
                 source="pump-coin", initial_virtual_quote_reserves=None, depth=new_depth, chain=chain,
                 _remaining=rem, notes=notes + ["starting reserves are computed by the program from the live "
                                                "reserves of every coin on the chain"])
