"""Offline tests for pairs (quote mints) and pump's create options. No network, no keys, nothing sent.

Golden values are from a real mainnet create on 2026-11-26 UTC (a coin paired with a migrated pump coin,
with a dev buy in the quote coin):
  56Q8tk7WU2pt7fyR6jpTpCfM26zdfqoNyN472DVxJv5hBte6MKwjEvhxEJkWTxUjxpJukMRXUd9P3Ss2Huo2XwgR
"""
from __future__ import annotations

import importlib
import json
import os
import struct
import sys

import pytest
from solders.keypair import Keypair

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

# ---- the real transaction ------------------------------------------------------------------------
REAL_USER = "HJKuPTUV8eG8xzHJhqfwzmwZ4keRfSdNmnTXT7pmQCdP"
REAL_MINT = "F6JUwJvSEYmaw2mBozYdz7dEVmtzSGV9HYoYNXVSpump"
REAL_QUOTE = "2wFZyxefrN4bSDwh2Dj69v4GPnsDRqMGaJwxwT7z8rwM"      # a migrated, SOL-paired pump coin
REAL_CREATOR = "C7AXydWT9NcEXc3aJGvqXHKdAWnkTWQFJu57yXnosbQ8"    # recorded by the program (holder rewards)
REAL_CREATE_ACCOUNTS = [
    REAL_MINT, "TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM", "BSN3SpFHyhD5NTDF8CrNBk3vcsJZdG6H1PMnmQ6fYrkU",
    "AETnbJg8qsQDWddwNhZYwufNJwmci4a1KNJezBWT6DWF", "4wTV1YmiEkRvAtNtsSGPtUrqRYQMe5SKy2uB4Jjaxnjf", REAL_USER,
    "11111111111111111111111111111111", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL", "MAyhSmzXzV1pTf7LsNkrNwkWKTo4ougAJ1PPg47MD4e",
    "13ec7XdrjF3h3YcqBTFDSReRcUFwbCnJaAQspM4j6DDJ", "BwWK17cbHxwWBKZkUYvzxLcNQ1YVyaFezduWbtm2de6s",
    "4K6FYYKpVAwxqjC6GZLep4k5G4N5q7PrWKKuiHoYf1ks", "Hf4Hag7goVGUnNduUWYCF3MtCcc4xShi3VeL7U1wHLqF",
    "Ce6TQqeHC9p8KetsN6JsjHK7UTZk7nasjjnr7XxXp9F1", "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
    # remaining accounts: quote mint, curve's quote account, quote token program, quote-control,
    # quote coin's curve, its PumpSwap pool, the pool's base vault, the pool's quote vault
    REAL_QUOTE, "9wX5V14yzs1CSTMZGqFjVpwFKD66HVQz4cmXWQkNRXD7", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "6z6GDdfb2AjR9ZhJmAUQ5cipJCVxQvLJhB2H8mCwTFBP", "6mTnb9Li7wLzSUQXK1NNdxWEgqVHMsHfBKpga9tUvh3p",
    "5DRQge5YoTegN3pFoUqJKoeJ9nKgGnTcHcE5KhXZFPBd", "4KF9iGpXpTgwbcWc6SBMLnCVRf8LZ3CtztFMssCTc66Q",
    "GjEtEyCoKfL4NHnmdxocnzw7HJjTVmDXDpPEDSLX37LW"]
REAL_FEE_RECIPIENT = "Fso3Ggq2Um1pQT6Uzq8wDicgRh62vANYZUT8uqJd2fXh"
REAL_BUYBACK = "3BpXnfJaUTiwXnJNe7Ej1rcbzqTTQUvLShZaWazebsVR"
REAL_BUY_ACCOUNTS = [
    "4wTV1YmiEkRvAtNtsSGPtUrqRYQMe5SKy2uB4Jjaxnjf", REAL_MINT, REAL_QUOTE,
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL", REAL_FEE_RECIPIENT, "5AkgYsxQvYJY9aoXRJwedp6mvLXN6QLpoBtbdk82dvnB",
    REAL_BUYBACK, "6oLrFKZgmC9fUsa8gDaHtxTpPB2UtjkrrmFJ1KGm7BWT", "BSN3SpFHyhD5NTDF8CrNBk3vcsJZdG6H1PMnmQ6fYrkU",
    "AETnbJg8qsQDWddwNhZYwufNJwmci4a1KNJezBWT6DWF", "9wX5V14yzs1CSTMZGqFjVpwFKD66HVQz4cmXWQkNRXD7", REAL_USER,
    "APJU9PsE6zDqG95QMkhxJJ49sm61guudguMFY435iBwG", "8N1MSXa82gV1giHGjTZc9qGj2q5snZbU5aRGKETvDJeV",
    "UpJpy8kyKoiGecidazBmgND3EcaQufukPGkVRUREAUg", "AsuC1JH5h2LRV2bmMgTkXtRKiRs3mBBxW1HB87dWaGC3",
    "7fD9rDoGgYpwXo9zmAKDTX4sxvnwiUhayQie9SxAQkaH", "Hq2wp8uJ9jCPsYgNHex8RtqdvMPfVGoYwjvF1ATiwn2Y",
    "PtwGk4LjCsKa4FwAb6SoLgH1R2GQQoQAEkZoHSkZbML", "8pTo65gYuHQvQrbtx1ezC3JNfokYDKgoXcWWkt8gxHxA",
    "8Wf5TiAheLUqBrKXeYg2JtAFFMWtKdG2BSFgqUcPVwTt", "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ",
    "11111111111111111111111111111111", "Ce6TQqeHC9p8KetsN6JsjHK7UTZk7nasjjnr7XxXp9F1",
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"]

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
ZEC = "A7bdiYdS5GjqGFtxf17ppRHtDKPkkRqbKtR27dxvQXaS"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
DEFAULT = "11111111111111111111111111111111"
GLOBAL = {
    "initial_virtual_token_reserves": 1_073_000_000_000_000, "initial_virtual_sol_reserves": 30_000_000_000,
    "initial_real_token_reserves": 793_100_000_000_000, "token_total_supply": 1_000_000_000_000_000,
    "fee_basis_points": 95, "fee_recipient": REAL_FEE_RECIPIENT, "fee_recipients": [REAL_FEE_RECIPIENT],
    "reserved_fee_recipient": "GesfTA3X2arioaHp8bbKdjG9vJtskViWACZoYvxp4twS",
    "reserved_fee_recipients": ["4budycTjhs9fD6xw62VBducVTNgMgJJ5BgtKq7mAZwn6"],
    "buyback_fee_recipients": [REAL_BUYBACK], "initial_virtual_quote_reserves": 4_292_000_000,
    "whitelisted_quote_mints": [USDC], "creator_fee_configurable": True, "max_configurable_creator_fee_bps": 100,
    "is_holder_reward_enabled": True, "mayhem_mode_enabled": True, "max_curve_depth": 5}


@pytest.fixture()
def mods(tmp_path, monkeypatch):
    monkeypatch.setenv("LAUNCHER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LAUNCHER_RPC_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("LAUNCHER_FEE_LAMPORTS", "0")
    monkeypatch.delenv("LAUNCHER_FEE_RECIPIENT", raising=False)
    monkeypatch.delenv("LAUNCHER_SIM_PROXY", raising=False)
    for name in [m for m in sys.modules if m.split(".")[0] in ("launcher", "web", "radar", "autosell")]:
        del sys.modules[name]
    ns = {n: importlib.import_module(f"launcher.{n}") for n in
          ("config", "solrpc", "quotes", "pumptx", "create", "feetools", "ops", "wallets")}

    def no_network(*a, **k):
        raise AssertionError("network call in an offline test")
    monkeypatch.setattr(ns["pumptx"].rpc, "call", no_network)
    monkeypatch.setattr(ns["pumptx"], "global_state", lambda: GLOBAL)
    ns["quotes"]._cache.clear()
    return ns


# ---- a tiny fake chain ---------------------------------------------------------------------------
class FakeRpc:
    """Stands in for solrpc.Rpc: account()/accounts() served from a dict, anything else fails."""

    def __init__(self, accounts: dict):
        self.store = accounts

    def account(self, address):
        return self.store.get(address)

    def accounts(self, addresses):
        return [self.store.get(a) for a in addresses]

    def call(self, *a, **k):
        raise AssertionError("network call in an offline test")


def _borsh(idl, type_name: str, values: dict) -> bytes:
    out = b""
    for f in idl.types[type_name]["fields"]:
        v, ty = values.get(f["name"]), f["type"]
        if ty == "u64":
            out += struct.pack("<Q", int(v or 0))
        elif ty == "u8":
            out += bytes([int(v or 0)])
        elif ty == "bool":
            out += bytes([1 if v else 0])
        elif ty == "pubkey":
            from solders.pubkey import Pubkey
            out += bytes(Pubkey.from_string(v or DEFAULT))
        else:
            raise AssertionError(f"unsupported field type {ty}")
    return out


def curve_account(s, creator=REAL_USER, quote_mint=DEFAULT, depth=0, complete=False, mayhem=False,
                  holder=False, creator_fee=0):
    idl = s.IDLS[s.PUMP]
    disc = next(d for d, n in idl.accounts.items() if n == "BondingCurve")
    data = disc + _borsh(idl, "BondingCurve", {"creator": creator, "quote_mint": quote_mint, "depth": depth,
                                               "complete": complete, "is_mayhem_mode": mayhem,
                                               "is_holder_reward": holder, "creator_fee": creator_fee})
    return {"lamports": 2_000_000, "owner": s.PUMP, "data": data}


def mint_account(prog=TOKEN22, decimals=6):
    data = bytearray(82)
    data[44] = decimals
    return {"lamports": 1_461_600, "owner": prog, "data": bytes(data)}


def pool_account(Q, mint, quote_mint, coin_creator=REAL_USER, creator_fees=0):
    from solders.pubkey import Pubkey
    pk = lambda a: bytes(Pubkey.from_string(a))  # noqa: E731
    base_vault, quote_vault = str(Keypair().pubkey()), str(Keypair().pubkey())
    data = (bytes(8) + bytes([255]) + struct.pack("<H", 0) + pk(Q.pool_authority_pda(mint)) + pk(mint) + pk(quote_mint)
            + pk(str(Keypair().pubkey())) + pk(base_vault) + pk(quote_vault) + struct.pack("<Q", 1) + pk(coin_creator)
            + bytes([0, 0]) + bytes(16) + struct.pack("<Q", 0) + bytes([0, 0]) + struct.pack("<QQ", 0, creator_fees))
    return {"lamports": 3_000_000, "owner": Q.PUMP_AMM, "data": data}, base_vault, quote_vault


def new_mint() -> str:
    return str(Keypair().pubkey())


# ---- derivations checked against the real transaction -----------------------------------------------
def test_derivations_match_a_real_mainnet_create(mods):
    Q, s = mods["quotes"], mods["solrpc"]
    assert Q.QUOTE_CONTROL == "6z6GDdfb2AjR9ZhJmAUQ5cipJCVxQvLJhB2H8mCwTFBP"
    assert s.bonding_curve_pda(REAL_QUOTE) == "6mTnb9Li7wLzSUQXK1NNdxWEgqVHMsHfBKpga9tUvh3p"
    assert Q.canonical_pool_pda(REAL_QUOTE, s.WSOL) == "5DRQge5YoTegN3pFoUqJKoeJ9nKgGnTcHcE5KhXZFPBd"
    assert Q.ata(s.bonding_curve_pda(REAL_MINT), REAL_QUOTE, TOKEN22) == "9wX5V14yzs1CSTMZGqFjVpwFKD66HVQz4cmXWQkNRXD7"


def test_create_accounts_and_data_match_a_real_pump_coin_pair_create(mods):
    Q, T, s = mods["quotes"], mods["pumptx"], mods["solrpc"]
    pool, base_vault, quote_vault = pool_account(Q, REAL_QUOTE, s.WSOL)
    # use the real pool's vault addresses so the whole account list can be compared
    from solders.pubkey import Pubkey
    data = bytearray(pool["data"])
    data[139:171] = bytes(Pubkey.from_string("4KF9iGpXpTgwbcWc6SBMLnCVRf8LZ3CtztFMssCTc66Q"))
    data[171:203] = bytes(Pubkey.from_string("GjEtEyCoKfL4NHnmdxocnzw7HJjTVmDXDpPEDSLX37LW"))
    pool["data"] = bytes(data)
    rpc = FakeRpc({REAL_QUOTE: mint_account(), s.bonding_curve_pda(REAL_QUOTE): curve_account(s, complete=True),
                   Q.canonical_pool_pda(REAL_QUOTE, s.WSOL): pool})
    q = Q.resolve(REAL_QUOTE, rpc, GLOBAL)
    assert (q.source, q.depth, q.chain, q.initial_virtual_quote_reserves) == ("pump-coin", 1, [REAL_QUOTE], None)
    ix = T.create_v2_ix(REAL_USER, REAL_MINT, "Name", "SYM", "https://example.org/m.json", creator=REAL_CREATOR,
                        creator_fee_bps=30, holder_reward=True, quote=q)
    assert [str(a.pubkey) for a in ix.accounts] == REAL_CREATE_ACCOUNTS
    assert [a.is_writable for a in ix.accounts[16:]] == [False, True, False, False, False, False, False, False]
    assert not any(a.is_signer for a in ix.accounts[16:])
    # the real transaction's last 11 bytes: mayhem=0, cashback=0, creator_fee_bps=30 (u64), holder_reward=1
    assert bytes(ix.data)[-11:] == bytes.fromhex("00001e0000000000000001")
    assert bytes(ix.data)[-43:-11] == bytes(Pubkey.from_string(REAL_CREATOR))


def test_quote_dev_buy_accounts_match_the_real_buy_exact_quote_in_v2(mods):
    Q, T = mods["quotes"], mods["pumptx"]
    q = Q.Quote(mint=REAL_QUOTE, symbol="Q", decimals=6, token_program=TOKEN22, source="pump-coin", depth=1)
    ix = T.buy_exact_quote_in_v2_ix(REAL_USER, REAL_MINT, 159704212, 1176306367, creator=REAL_CREATOR, quote=q,
                                    bb=REAL_BUYBACK)
    assert [str(a.pubkey) for a in ix.accounts] == REAL_BUY_ACCOUNTS
    # same 17 data bytes as the real instruction: spend, min_tokens_out, partial_fill=0
    assert bytes(ix.data) == bytes.fromhex("c2ab1c46684d5b2f" + "94e4840900000000" + "bf021d4600000000" + "00")
    assert [str(a.pubkey) for a in ix.accounts if a.is_signer] == [REAL_USER]


# ---- the four kinds of pair -----------------------------------------------------------------------
def test_sol_is_the_default_and_adds_nothing(mods):
    Q, T = mods["quotes"], mods["pumptx"]
    for spec in (None, "", "SOL", "sol", "WSOL", "So11111111111111111111111111111111111111112"):
        assert Q.resolve(spec, FakeRpc({}), GLOBAL) is Q.SOL
    assert Q.SOL.remaining_accounts(new_mint()) == []
    m = new_mint()
    plain = T.create_v2_ix(REAL_USER, m, "A", "A", "u")
    assert len(plain.accounts) == 16 and bytes(plain.data)[-11:] == bytes(11)
    assert bytes(T.create_v2_ix(REAL_USER, m, "A", "A", "u", quote=Q.SOL).data) == bytes(plain.data)


def test_usdc_pair_has_three_remaining_accounts(mods):
    Q, s = mods["quotes"], mods["solrpc"]
    q = Q.resolve("USDC", FakeRpc({USDC: mint_account(TOKEN, 6)}), GLOBAL)
    assert (q.source, q.mint, q.decimals, q.token_program, q.depth) == ("usdc", USDC, 6, TOKEN, 0)
    assert q.initial_virtual_quote_reserves == 4_292_000_000 and not q.custom_pair
    m = new_mint()
    rem = q.remaining_accounts(m)
    assert rem == [(USDC, False, False), (Q.ata(s.bonding_curve_pda(m), USDC, TOKEN), False, True), (TOKEN, False, False)]


def test_listed_pair_adds_the_quote_control_account(mods):
    Q, s = mods["quotes"], mods["solrpc"]
    idl = s.IDLS[s.PUMP]
    disc = next(d for d, n in idl.accounts.items() if n == "QuoteControl")
    from solders.pubkey import Pubkey
    qc = (disc + bytes(32) + bytes(32) + bytes(32) + struct.pack("<I", 1) + bytes(Pubkey.from_string(ZEC))
          + struct.pack("<Q", 423_568_439))
    rpc = FakeRpc({ZEC: mint_account(TOKEN, 8), Q.QUOTE_CONTROL: {"lamports": 1, "owner": s.PUMP, "data": qc}})
    q = Q.resolve("zec", rpc, GLOBAL)      # symbol -> bundled snapshot -> re-checked against the (fake) chain
    assert (q.source, q.mint, q.decimals, q.custom_pair) == ("listed", ZEC, 8, True)
    assert q.initial_virtual_quote_reserves == 423_568_439
    rem = q.remaining_accounts(new_mint())
    assert len(rem) == 4 and rem[3] == (Q.QUOTE_CONTROL, False, False)
    assert q.units(0.01) == 1_000_000 and q.ui(1_000_000) == 0.01


def test_pump_coin_chain_depth_two(mods):
    Q, s = mods["quotes"], mods["solrpc"]
    a, b = new_mint(), new_mint()          # SOL -> a -> b ; the new coin pairs with b
    rpc = FakeRpc({b: mint_account(), s.bonding_curve_pda(b): curve_account(s, quote_mint=a, depth=1),
                   s.bonding_curve_pda(a): curve_account(s)})
    q = Q.resolve(b, rpc, GLOBAL)
    assert (q.source, q.depth, q.chain) == ("pump-coin", 2, [b, a])
    rem = q.remaining_accounts(new_mint())
    assert [x[0] for x in rem[3:]] == [Q.QUOTE_CONTROL, s.bonding_curve_pda(b), s.bonding_curve_pda(a)]


def test_pump_coin_pairs_that_the_program_refuses_are_refused_early(mods):
    Q, s = mods["quotes"], mods["solrpc"]
    m = new_mint()
    with pytest.raises(Q.QuoteError, match="neither"):          # a normal token that is not a pump coin
        Q.resolve(m, FakeRpc({m: mint_account()}), GLOBAL)
    with pytest.raises(Q.QuoteError, match="not a token mint"):
        Q.resolve(m, FakeRpc({}), GLOBAL)
    with pytest.raises(Q.QuoteError, match="mayhem"):
        Q.resolve(m, FakeRpc({m: mint_account(), s.bonding_curve_pda(m): curve_account(s, mayhem=True)}), GLOBAL)
    with pytest.raises(Q.QuoteError, match="depth"):
        Q.resolve(m, FakeRpc({m: mint_account(), s.bonding_curve_pda(m): curve_account(s, quote_mint=new_mint(), depth=5)}), GLOBAL)
    with pytest.raises(Q.QuoteError, match="AwaitingMigration"):  # complete curve, pool not created yet
        Q.resolve(m, FakeRpc({m: mint_account(), s.bonding_curve_pda(m): curve_account(s, complete=True)}), GLOBAL)
    other = new_mint()                                             # bottom of the chain paired with an unlisted mint
    with pytest.raises(Q.QuoteError, match="unlisted"):
        Q.resolve(m, FakeRpc({m: mint_account(), s.bonding_curve_pda(m): curve_account(s, quote_mint=other)}), GLOBAL)


def test_bundled_snapshot_is_usable_and_symbols_are_never_ambiguous(mods):
    Q = mods["quotes"]
    rows = Q.snapshot()["mints"]
    assert len(rows) > 100 and rows[0]["mint"] == USDC
    assert Q.symbol_to_mint("usdc") == USDC and Q.symbol_to_mint("$ZEC") == ZEC
    with pytest.raises(Q.QuoteError, match="unknown quote symbol"):
        Q.symbol_to_mint("NOT_A_LISTED_SYMBOL")
    assert all(mods["solrpc"].is_valid_pubkey(r["mint"]) for r in rows)
    json.dumps(rows)


def test_ambiguous_symbol_is_refused(mods, monkeypatch):
    Q = mods["quotes"]
    monkeypatch.setattr(Q, "snapshot", lambda: {"mints": [{"mint": USDC, "symbol": "DUP"}, {"mint": ZEC, "symbol": "dup"}]})
    with pytest.raises(Q.QuoteError, match="matches 2"):
        Q.symbol_to_mint("DUP")


# ---- create options ---------------------------------------------------------------------------------
def test_create_option_bytes(mods):
    T = mods["pumptx"]
    m = new_mint()
    tail = lambda **k: bytes(T.create_v2_ix(REAL_USER, m, "A", "A", "u", **k).data)[-11:]  # noqa: E731
    assert tail(mayhem=True) == bytes([1]) + bytes(10)
    assert tail(cashback=True) == bytes([0, 1]) + bytes(9)
    assert tail(creator_fee_bps=100) == bytes([0, 0]) + struct.pack("<Q", 100) + bytes([0])
    assert tail(holder_reward=True) == bytes(10) + bytes([1])
    from solders.pubkey import Pubkey
    other = new_mint()
    assert bytes(T.create_v2_ix(REAL_USER, m, "A", "A", "u", creator=other).data)[-43:-11] == bytes(Pubkey.from_string(other))


def test_make_opts_validation(mods, monkeypatch):
    c, Q = mods["create"], mods["quotes"]
    listed = Q.Quote(mint=ZEC, symbol="ZEC", decimals=8, token_program=TOKEN, source="listed",
                     initial_virtual_quote_reserves=423_568_439)
    monkeypatch.setattr(Q, "resolve", lambda spec, rpc, g: listed)
    o, warn = c.make_opts({})
    assert o.quote.is_sol and not (o.mayhem or o.cashback or o.holder_reward or o.creator or o.creator_fee_bps) and not warn
    with pytest.raises(ValueError, match="valid Solana address"):
        c.make_opts({"creator": "not-an-address"})
    with pytest.raises(ValueError, match="valid Solana address"):
        c.make_opts({"creator": DEFAULT})
    with pytest.raises(ValueError, match="maximum of 100"):
        c.make_opts({"quote": "ZEC", "creator_fee_bps": 101})
    o, warn = c.make_opts({"quote": "ZEC", "creator_fee_bps": 100, "creator": REAL_CREATOR})
    assert o.creator_fee_bps == 100 and o.creator == REAL_CREATOR and any("accrue to" in w for w in warn)
    _, warn = c.make_opts({"creator_fee_bps": 50})
    assert any("only settable on custom pairs" in w for w in warn)
    _, warn = c.make_opts({"quote": "ZEC", "mayhem": True})
    assert any("MayhemModeQuoteMintNotAllowed" in w for w in warn)
    _, warn = c.make_opts({"cashback": "true", "holder_reward": 1})
    assert any("CashbackDeprecated" in w for w in warn) and any("permanent" in w for w in warn)
    with pytest.raises(ValueError, match="offline"):
        c.make_opts({"quote": "USDC"}, offline=True)


def test_explain_err_names_pump_errors(mods):
    c = mods["create"]
    assert "MayhemModeQuoteMintNotAllowed (6071)" in c.explain_err({"InstructionError": [0, {"Custom": 6071}]})
    assert "CashbackDeprecated (6082)" in c.explain_err({"InstructionError": [0, {"Custom": 6082}]})
    assert c.explain_err("AccountNotFound") is None and c.explain_err(None) is None


# ---- building whole transactions offline ------------------------------------------------------------
def test_build_usdc_pair_with_dev_buy(mods):
    Q, T = mods["quotes"], mods["pumptx"]
    q = Q.Quote(mint=USDC, symbol="USDC", decimals=6, token_program=TOKEN, source="usdc",
                initial_virtual_quote_reserves=4_292_000_000)
    tx, info = T.build(REAL_USER, Keypair(), "Pair", "PAIR", "https://example.org/m.json", 5.0, 0.0001, 600_000,
                       blockhash=T.OFFLINE_BLOCKHASH, opts=T.CreateOpts(quote=q), probe={"buyback_recipient": REAL_BUYBACK})
    assert bytes(tx)[0] == 0x81 and tx.n_sig == 2 and not tx.signed
    assert [i.split(" ")[0] for i in info["instructions"]] == ["pump.create_v2", "AssociatedToken.CreateIdempotent",
                                                              "pump.buy_exact_quote_in_v2"]
    d = info["dev_buy"]
    # the same numbers a mainnet simulation produced for a 5 USDC first buy (it bought 1,233,148.67 tokens)
    assert d["asset"] == "USDC" and d["spend_units"] == 5_000_000 and d["tokens"] == 1_233_148_918_793
    assert d["min_tokens_out"] == d["tokens"] * 9700 // 10_000 and 0.12 < d["pct_supply"] < 0.13
    assert T.BUY_EXACT_QUOTE_IN_V2 + struct.pack("<QQ", 5_000_000, d["min_tokens_out"]) + bytes([0]) in bytes(tx)
    with pytest.raises(ValueError, match="unsigned"):
        T.send_and_confirm(tx)


def test_pump_coin_dev_buy_needs_the_probe(mods):
    Q, T = mods["quotes"], mods["pumptx"]
    q = Q.Quote(mint=REAL_QUOTE, symbol="Q", decimals=6, token_program=TOKEN22, source="pump-coin", depth=1)
    with pytest.raises(ValueError, match="create-only simulation"):
        T.build(REAL_USER, Keypair(), "A", "A", "u", 10.0, 0, 600_000, blockhash=T.OFFLINE_BLOCKHASH, opts=T.CreateOpts(quote=q))
    tx, info = T.build(REAL_USER, Keypair(), "A", "A", "u", 10.0, 0, 600_000, blockhash=T.OFFLINE_BLOCKHASH,
                       opts=T.CreateOpts(quote=q, holder_reward=True),
                       probe={"creator": REAL_CREATOR, "virtual_quote_reserves": 136_685_846_422_329,
                              "buyback_recipient": REAL_BUYBACK},
                       extra_atas=[(REAL_BUYBACK, REAL_QUOTE, TOKEN22)])
    assert len(info["instructions"]) == 4 and info["dev_buy"]["virtual_quote_reserves"] == 136_685_846_422_329
    # the buy pays the creator vault of the address the PROGRAM recorded, not of the dev wallet
    from solders.pubkey import Pubkey
    assert bytes(Pubkey.from_string(mods["solrpc"].creator_vault_pda(REAL_CREATOR))) in bytes(tx)
    assert bytes(Pubkey.from_string(mods["solrpc"].creator_vault_pda(REAL_USER))) not in bytes(tx)


def test_sol_dev_buy_uses_the_creator_and_mayhem_recipients(mods):
    T, s = mods["pumptx"], mods["solrpc"]
    from solders.pubkey import Pubkey
    other = new_mint()
    tx, info = T.build(REAL_USER, Keypair(), "A", "A", "u", 0.1, 0, 300_000, blockhash=T.OFFLINE_BLOCKHASH,
                       opts=T.CreateOpts(creator=other, mayhem=True))
    raw = bytes(tx)
    assert bytes(Pubkey.from_string(s.creator_vault_pda(other))) in raw
    assert bytes(Pubkey.from_string(REAL_FEE_RECIPIENT)) not in raw       # mayhem coins use the reserved recipients
    assert any(bytes(Pubkey.from_string(r)) in raw for r in T.fee_recipients(mayhem=True)[0])
    assert info["instructions"][-1].startswith("pump.buy_v2") and info["dev_buy"]["asset"] == "SOL"


def test_dev_buy_cap_binds_non_sol_pairs(mods):
    c, T, Q = mods["create"], mods["pumptx"], mods["quotes"]
    cap = T.max_dev_buy_pct()
    assert 6 < cap < 7                                           # 2 SOL on a 30 SOL virtual curve
    with pytest.raises(ValueError):
        c.check_dev_buy(-1)
    with pytest.raises(ValueError):
        c.check_dev_buy(mods["config"].MAX_DEV_BUY + 1)
    usdc = Q.Quote(mint=USDC, symbol="USDC", decimals=6, token_program=TOKEN, source="usdc",
                   initial_virtual_quote_reserves=4_292_000_000)
    assert c.check_dev_buy(250, usdc) == 250                     # units differ per asset; the share cap decides
    assert T.quote_buy_estimate(usdc.units(250), 4_292_000_000)["pct_supply"] < cap
    assert T.quote_buy_estimate(usdc.units(400), 4_292_000_000)["pct_supply"] > cap


def test_offline_cli_paths(mods, capsys):
    main = importlib.import_module("launcher.__main__").main
    assert main(["create", "--name", "A", "--ticker", "A", "--offline", "--holder-rewards", "--creator", REAL_CREATOR]) == 0
    out = capsys.readouterr().out
    assert "holder_reward" in out and REAL_CREATOR in out and "Nothing was signed or sent" in out
    assert main(["create", "--name", "A", "--ticker", "A", "--offline", "--quote", "USDC"]) == 1
    assert "use --dry-run" in capsys.readouterr().err
    assert main(["quotes"]) == 0
    assert "USDC" in capsys.readouterr().out
