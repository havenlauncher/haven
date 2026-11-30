"""solrpc.py: small Solana JSON-RPC client + pump.fun IDL decoder.

- Endpoint from LAUNCHER_RPC_URL (default: the public mainnet endpoint).
- Client-side rate limit, retry/backoff on 429 / transient errors.
- Optional disk cache for confirmed transactions under <data dir>/cache/tx/.
- Generic Anchor/borsh decoder driven by the public pump.fun IDL in ./idl/pump.json
  (from github.com/pump-fun/pump-public-docs), tolerant of truncated/older layouts.
"""
from __future__ import annotations

import math
import base64
import json
import os
import struct
import threading
import time
from typing import Any

import base58
import requests
from solders.pubkey import Pubkey

from . import config

HERE = os.path.dirname(os.path.abspath(__file__))
RPC_URL = config.RPC_URL
MIN_INTERVAL = config.RPC_MIN_INTERVAL  # 0.28 = ~3.5 req/s, fine for the public endpoint
CACHE_DIR = config.TX_CACHE_DIR

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMP_FEES = "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ"
WSOL = "So11111111111111111111111111111111111111112"
TOKEN_PROGRAMS = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
EVENT_IX_TAG = bytes.fromhex("e445a52e51cb9a1d")  # sha256("anchor:event")[:8]
RENT_SYSVAR = "SysvarRent111111111111111111111111111111111"


def rent_exempt_empty(data: bytes) -> int:
    """Minimum balance of a 0-byte account, from the rent sysvar. The rate changes on mainnet, so it
    is read from chain, never assumed."""
    if len(data) < 17:
        raise ValueError("could not read the rent rate from chain")
    per_byte, threshold = struct.unpack_from("<Qd", data)
    rent = 128 * per_byte * threshold
    if not 0 < rent < 2 ** 53:
        raise ValueError("could not read the rent rate from chain")
    return math.ceil(rent)


class RpcError(Exception):
    pass


class Rpc:
    def __init__(self, url: str = RPC_URL, cache: bool = False):
        self.url = url
        self.cache = cache
        self.calls = 0
        self._lock = threading.Lock()
        self._last = 0.0
        self.s = requests.Session()
        if cache:
            os.makedirs(CACHE_DIR, exist_ok=True)

    def call(self, method: str, params: list, retries: int = 6) -> Any:
        delay = 1.0
        last = "no attempt"
        for _attempt in range(retries):
            with self._lock:
                wait = MIN_INTERVAL - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
            self.calls += 1
            try:
                r = self.s.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                                timeout=30)
            except requests.RequestException as e:
                last = str(e)
                time.sleep(delay); delay *= 2
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
                time.sleep(delay); delay = min(delay * 2, 12)
                continue
            try:
                j = r.json()
            except ValueError:
                last = "bad json"
                time.sleep(delay); delay *= 2
                continue
            if "error" in j:
                code = j["error"].get("code")
                last = f"{code} {j['error'].get('message')}"
                if code in (-32005, -32014, -32004, -32007, 429):  # rate/slot-not-available style errors
                    time.sleep(delay); delay = min(delay * 2, 12)
                    continue
                raise RpcError(last)
            return j.get("result")
        raise RpcError(f"{method} failed after {retries} tries: {last}")

    # ---- helpers -------------------------------------------------------
    def signatures(self, address: str, limit: int = 1000, before: str | None = None,
                   until: str | None = None) -> list[dict]:
        """Newest-first signatures, paginated up to `limit`."""
        out: list[dict] = []
        while len(out) < limit:
            opts: dict = {"limit": min(1000, limit - len(out))}
            if before:
                opts["before"] = before
            if until:
                opts["until"] = until
            page = self.call("getSignaturesForAddress", [address, opts]) or []
            out.extend(page)
            if len(page) < opts["limit"]:
                break
            before = page[-1]["signature"]
        return out

    def tx(self, sig: str) -> dict | None:
        path = os.path.join(CACHE_DIR, sig + ".json")
        if self.cache and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        t = self.call("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1,
                                               "commitment": "confirmed"}])
        if t and self.cache:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(t, f)
        return t

    def account(self, address: str) -> dict | None:
        r = self.call("getAccountInfo", [address, {"encoding": "base64", "commitment": "confirmed"}])
        v = (r or {}).get("value")
        if not v:
            return None
        return {"lamports": v["lamports"], "owner": v["owner"], "data": base64.b64decode(v["data"][0]),
                "executable": v.get("executable", False)}

    def accounts(self, addresses: list[str]) -> list[dict | None]:
        out: list[dict | None] = []
        for i in range(0, len(addresses), 100):
            r = self.call("getMultipleAccounts", [addresses[i:i + 100], {"encoding": "base64",
                                                                          "commitment": "confirmed"}])
            for v in (r or {}).get("value", []):
                out.append(None if not v else {"lamports": v["lamports"], "owner": v["owner"],
                                               "data": base64.b64decode(v["data"][0])})
        return out

    def token_accounts(self, owner: str, mint: str) -> list[dict]:
        r = self.call("getTokenAccountsByOwner", [owner, {"mint": mint}, {"encoding": "jsonParsed"}])
        return (r or {}).get("value", [])


# ---- PDAs ------------------------------------------------------------------
def pda(seeds: list[bytes], program: str) -> str:
    return str(Pubkey.find_program_address(seeds, Pubkey.from_string(program))[0])


def pk(s: str) -> bytes:
    return bytes(Pubkey.from_string(s))


def bonding_curve_pda(mint: str) -> str:
    return pda([b"bonding-curve", pk(mint)], PUMP)


def sharing_config_pda(mint: str) -> str:
    return pda([b"sharing-config", pk(mint)], PUMP_FEES)


def creator_vault_pda(creator: str) -> str:
    return pda([b"creator-vault", pk(creator)], PUMP)


def is_valid_pubkey(s: str) -> bool:
    try:
        Pubkey.from_string(s.strip())
        return True
    except Exception:
        return False


# ---- IDL decoder -----------------------------------------------------------
class _Short(Exception):
    pass


class Idl:
    def __init__(self, path: str):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        self.address = d["address"]
        self.types = {t["name"]: t["type"] for t in d.get("types", [])}
        self.events = {bytes(e["discriminator"]): e["name"] for e in d.get("events", [])}
        self.accounts = {bytes(a["discriminator"]): a["name"] for a in d.get("accounts", [])}
        self.ixs = {bytes(i["discriminator"]): i for i in d.get("instructions", [])}

    def decode_type(self, name: str, b: bytes, o: int = 0) -> tuple[dict, int]:
        """Decode struct `name`; on truncation returns the fields decoded so far."""
        t = self.types[name]
        out: dict = {}
        if t["kind"] == "struct":
            for f in t["fields"]:
                try:
                    out[f["name"]], o = self._val(f["type"], b, o)
                except _Short:
                    out["_truncated"] = True
                    break
            return out, o
        raise ValueError("not a struct")

    def _val(self, ty: Any, b: bytes, o: int) -> tuple[Any, int]:
        fixed = {"u8": ("<B", 1), "i8": ("<b", 1), "u16": ("<H", 2), "i16": ("<h", 2), "u32": ("<I", 4),
                 "i32": ("<i", 4), "u64": ("<Q", 8), "i64": ("<q", 8)}
        if isinstance(ty, str):
            if ty in fixed:
                fmt, n = fixed[ty]
                if o + n > len(b):
                    raise _Short
                return struct.unpack_from(fmt, b, o)[0], o + n
            if ty in ("u128", "i128"):
                if o + 16 > len(b):
                    raise _Short
                return int.from_bytes(b[o:o + 16], "little", signed=ty == "i128"), o + 16
            if ty == "bool":
                if o + 1 > len(b):
                    raise _Short
                return b[o] == 1, o + 1
            if ty == "pubkey":
                if o + 32 > len(b):
                    raise _Short
                return str(Pubkey.from_bytes(b[o:o + 32])), o + 32
            if ty in ("string", "bytes"):
                n, o = self._val("u32", b, o)
                if o + n > len(b):
                    raise _Short
                raw = b[o:o + n]
                return (raw.decode("utf-8", "replace") if ty == "string" else raw.hex()), o + n
            raise ValueError(ty)
        if "vec" in ty:
            n, o = self._val("u32", b, o)
            if n > 10_000:
                raise _Short
            arr = []
            for _ in range(n):
                v, o = self._val(ty["vec"], b, o)
                arr.append(v)
            return arr, o
        if "option" in ty:
            flag, o = self._val("u8", b, o)
            if not flag:
                return None, o
            return self._val(ty["option"], b, o)
        if "array" in ty:
            inner, n = ty["array"]
            arr = []
            for _ in range(n):
                v, o = self._val(inner, b, o)
                arr.append(v)
            return arr, o
        if "defined" in ty:
            name = ty["defined"]["name"]
            t = self.types[name]
            if t["kind"] == "enum":
                idx, o = self._val("u8", b, o)
                v = t["variants"][idx]
                if v.get("fields"):
                    raise ValueError("enum with fields unsupported")
                return v["name"], o
            out = {}
            for f in t["fields"]:
                out[f["name"]], o = self._val(f["type"], b, o)
            return out, o
        raise ValueError(str(ty))


IDLS = {PUMP: Idl(os.path.join(HERE, "idl", "pump.json"))}


def decode_account(program: str, data: bytes) -> tuple[str | None, dict]:
    idl = IDLS.get(program)
    if not idl or len(data) < 8:
        return None, {}
    name = idl.accounts.get(data[:8])
    if not name:
        return None, {}
    v, _ = idl.decode_type(name, data, 8)
    return name, v


def tx_events(tx: dict) -> list[dict]:
    """All pump Anchor events in a tx (emit_cpi inner ixs + 'Program data' logs, deduped)."""
    out: list[dict] = []
    seen: set[bytes] = set()
    meta = tx.get("meta") or {}
    for grp in meta.get("innerInstructions") or []:
        for ix in grp.get("instructions", []):
            prog = ix.get("programId")
            if prog not in IDLS or "data" not in ix:
                continue
            try:
                b = base58.b58decode(ix["data"])
            except Exception:
                continue
            if b[:8] != EVENT_IX_TAG:
                continue
            raw = b[8:]
            name = IDLS[prog].events.get(raw[:8])
            if name and raw not in seen:
                seen.add(raw)
                v, _ = IDLS[prog].decode_type(name, raw, 8)
                out.append({"program": prog, "event": name, **v})
    # logs: track which program is executing to pick the right IDL
    stack: list[str] = []
    for line in meta.get("logMessages") or []:
        if line.startswith("Program ") and " invoke [" in line:
            stack.append(line.split()[1])
        elif line.startswith("Program ") and (line.endswith(" success") or " failed" in line):
            if stack:
                stack.pop()
        elif line.startswith("Program data: ") and stack and stack[-1] in IDLS:
            try:
                raw = base64.b64decode(line[14:])
            except Exception:
                continue
            idl = IDLS[stack[-1]]
            name = idl.events.get(raw[:8])
            if name and raw not in seen:
                seen.add(raw)
                v, _ = idl.decode_type(name, raw, 8)
                out.append({"program": stack[-1], "event": name, **v})
    return out


def account_keys(tx: dict) -> list[str]:
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
    la = (tx.get("meta") or {}).get("loadedAddresses") or {}
    return keys + la.get("writable", []) + la.get("readonly", [])


def sol_delta(tx: dict, address: str) -> int:
    """Lamport change of `address` in this tx (includes fee if it paid)."""
    keys = account_keys(tx)
    meta = tx["meta"]
    if address not in keys:
        return 0
    i = keys.index(address)
    return meta["postBalances"][i] - meta["preBalances"][i]


def token_deltas(tx: dict, owner: str) -> dict[str, float]:
    """mint -> ui amount change for token accounts owned by `owner`."""
    meta = tx["meta"]
    agg: dict[str, float] = {}
    for sign, key in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for tb in meta.get(key) or []:
            if tb.get("owner") != owner:
                continue
            amt = float(tb["uiTokenAmount"].get("uiAmount") or 0)
            agg[tb["mint"]] = agg.get(tb["mint"], 0.0) + sign * amt
    return {m: v for m, v in agg.items() if abs(v) > 1e-12}


def solscan_tx(sig: str) -> str:
    return f"https://solscan.io/tx/{sig}"


def solscan_acct(a: str) -> str:
    return f"https://solscan.io/account/{a}"
