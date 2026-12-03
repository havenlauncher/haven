"""Offline tests for creator-fee tools and wallet ops. No network, no real keys, nothing sent."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import struct
import sys

import pytest
from solders.keypair import Keypair
from solders.pubkey import Pubkey

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_pairs import (DEFAULT, GLOBAL, TOKEN, TOKEN22, USDC, FakeRpc, curve_account, mint_account,  # noqa: E402
                        mods, new_mint, pool_account)

__all__ = ["mods"]  # the fixture is shared with test_pairs


def keys(ix) -> list[str]:
    return [str(a.pubkey) for a in ix.accounts]


def flags(ix) -> list[tuple[bool, bool]]:
    return [(a.is_signer, a.is_writable) for a in ix.accounts]


def idl_ix(name: str) -> dict:
    with open(os.path.join(REPO, "launcher", "idl", "pump.json"), encoding="utf-8") as f:
        return next(i for i in json.load(f)["instructions"] if i["name"] == name)


# ---- instruction encodings ---------------------------------------------------------------------------
def test_discriminators_are_the_anchor_hashes(mods):
    F, T = mods["feetools"], mods["pumptx"]
    for name, disc in F.DISC.items():
        assert disc == hashlib.sha256(f"global:{name}".encode()).digest()[:8], name
    assert T.BUY_EXACT_QUOTE_IN_V2 == hashlib.sha256(b"global:buy_exact_quote_in_v2").digest()[:8]
    assert T.CREATE_V2 == hashlib.sha256(b"global:create_v2").digest()[:8]


def test_pump_fee_instructions_match_the_idl_account_lists(mods):
    """Same number of accounts, same signer / writable flags, same fixed addresses as the public IDL."""
    F, Q = mods["feetools"], mods["quotes"]
    creator, payer, mint = new_mint(), new_mint(), new_mint()
    built = {
        "collect_creator_fee_v2": F.collect_creator_fee_v2_ix(creator, Q.SOL),
        "sweep_creator_fee": F.sweep_creator_fee_ix(payer, mint, creator, Q.SOL),
        "claim_cashback_v2": F.claim_cashback_v2_ix(creator, Q.SOL),
        "distribute_creator_fees_v2": F.distribute_creator_fees_v2_ix(payer, mint, Q.SOL, []),
    }
    for name, ix in built.items():
        spec = idl_ix(name)
        assert bytes(ix.data)[:8] == bytes(spec["discriminator"]), name
        assert len(ix.accounts) == len(spec["accounts"]), name
        for meta, acc in zip(ix.accounts, spec["accounts"]):
            assert meta.is_signer == bool(acc.get("signer")), (name, acc["name"])
            assert meta.is_writable == bool(acc.get("writable")), (name, acc["name"])
            if acc.get("address"):
                assert str(meta.pubkey) == acc["address"], (name, acc["name"])
    assert bytes(built["distribute_creator_fees_v2"].data) == F.DISC["distribute_creator_fees_v2"] + bytes([1])


def test_trade_and_create_builders_match_the_idl_too(mods):
    T, Q = mods["pumptx"], mods["quotes"]
    user, mint = new_mint(), new_mint()
    for name, ix in (("create_v2", T.create_v2_ix(user, mint, "A", "A", "u")),
                     ("buy_v2", T.buy_v2_ix(user, mint, 1, 1)),
                     ("buy_exact_quote_in_v2", T.buy_exact_quote_in_v2_ix(user, mint, 1, 1, quote=Q.SOL))):
        spec = idl_ix(name)
        assert len(ix.accounts) == len(spec["accounts"]), name
        for meta, acc in zip(ix.accounts, spec["accounts"]):
            assert meta.is_signer == bool(acc.get("signer")), (name, acc["name"])
            if acc.get("address"):
                assert str(meta.pubkey) == acc["address"], (name, acc["name"])


def test_claim_accounts_sol_and_quote(mods):
    F, Q, s = mods["feetools"], mods["quotes"], mods["solrpc"]
    creator = new_mint()
    sol = F.collect_creator_fee_v2_ix(creator, Q.SOL)
    assert keys(sol)[0] == creator and keys(sol)[2] == s.creator_vault_pda(creator) and keys(sol)[4] == s.WSOL
    usdc = Q.Quote(mint=USDC, symbol="USDC", decimals=6, token_program=TOKEN, source="usdc")
    ix = F.collect_creator_fee_v2_ix(creator, usdc)
    assert keys(ix)[1] == Q.ata(creator, USDC, TOKEN) and keys(ix)[3] == Q.ata(s.creator_vault_pda(creator), USDC, TOKEN)
    assert not any(sg for sg, _ in flags(ix))           # permissionless: nobody but the fee payer signs
    amm = F.collect_coin_creator_fee_ix(creator, Q.SOL)
    assert len(amm.accounts) == 8 and str(amm.program_id) == Q.PUMP_AMM
    assert keys(amm)[3] == F.amm_vault_authority(creator) and keys(amm)[5] == Q.ata(creator, s.WSOL, TOKEN)
    sweep = F.amm_sweep_creator_fee_ix(new_mint(), new_mint(), new_mint(), creator, Q.SOL)
    assert len(sweep.accounts) == 12 and flags(sweep)[0] == (True, True) and keys(sweep)[1] == F.AMM_GLOBAL_CONFIG
    assert F.AMM_GLOBAL_CONFIG == "ADyA8hdefvWN2dbGGWFotbzWxrAvLW83WG6QCVXvJKqw"   # address given in pump's docs
    move = F.transfer_creator_fees_to_pump_v2_ix(new_mint(), creator, Q.SOL)
    assert len(move.accounts) == 12 and bytes(move.data) == F.DISC["transfer_creator_fees_to_pump_v2"]


def test_shares_validation_and_encoding(mods):
    F = mods["feetools"]
    a, b = new_mint(), new_mint()
    assert F.parse_shares([f"{a}:7000", f"{b}:30%"]) == [(a, 7000), (b, 3000)]
    assert F.parse_shares([f"{a}:100%"]) == [(a, 10_000)]
    for bad in ([], [f"{a}:9999"], [f"{a}:5000", f"{a}:5000"], [f"{a}:10000", f"{b}:0"], ["nope:10000"], [a],
                [f"{new_mint()}:1000" for _ in range(11)]):
        with pytest.raises(ValueError):
            F.parse_shares(bad)
    enc = F.encode_shareholders([(a, 7000), (b, 3000)])
    assert enc == struct.pack("<I", 2) + bytes(Pubkey.from_string(a)) + struct.pack("<H", 7000) + bytes(Pubkey.from_string(b)) + struct.pack("<H", 3000)


def test_fee_sharing_instructions(mods):
    F, Q, s = mods["feetools"], mods["quotes"], mods["solrpc"]
    creator, mint, pool = new_mint(), new_mint(), new_mint()
    cfg = s.sharing_config_pda(mint)
    c = F.create_fee_sharing_config_ix(creator, mint)
    assert len(c.accounts) == 13 and str(c.program_id) == s.PUMP_FEES and keys(c)[5] == cfg
    assert keys(c)[10] == s.PUMP_FEES and flags(c)[10] == (False, False)      # absent optional pool = program id
    assert flags(c)[2] == (True, True) and [k for k, f in zip(keys(c), flags(c)) if f[0]] == [creator]
    c2 = F.create_fee_sharing_config_ix(creator, mint, pool)
    assert keys(c2)[10] == pool and flags(c2)[10] == (False, True)
    shares = [(creator, 6000), (new_mint(), 4000)]
    u = F.update_fee_shares_v2_ix(creator, mint, shares, Q.SOL, [creator])
    assert len(u.accounts) == 19 + 1 and keys(u)[-1] == creator and flags(u)[-1] == (False, True)
    assert keys(u)[7] == s.creator_vault_pda(cfg) and keys(u)[17] == F.amm_vault_authority(cfg)
    assert bytes(u.data) == F.DISC["update_fee_shares_v2"] + F.encode_shareholders(shares)
    migrated = F.update_fee_shares_v2_ix(creator, mint, shares, Q.SOL, [creator], pool=pool)
    assert keys(migrated)[-2:] == [creator, pool]                             # pool last (found by simulation)
    usdc = Q.Quote(mint=USDC, symbol="USDC", decimals=6, token_program=TOKEN, source="usdc")
    d = F.distribute_creator_fees_v2_ix(new_mint(), mint, usdc, [creator, shares[1][0]])
    assert keys(d)[12:] == [creator, shares[1][0], Q.ata(creator, USDC, TOKEN), Q.ata(shares[1][0], USDC, TOKEN)]
    with pytest.raises(ValueError):
        F.update_fee_shares_v2_ix(creator, mint, [(creator, 5000)], Q.SOL, [creator])


# ---- claim planning ------------------------------------------------------------------------------------
def _status(creator, **k):
    base = {"creator": creator, "vault_units": 0, "amm_units": 0, "unswept_curve": 0, "unswept_pool": 0, "coins": [],
            "is_sharing_config": False}
    base.update(k)
    return base


def test_claim_plan_shapes(mods):
    F, Q = mods["feetools"], mods["quotes"]
    creator, other = new_mint(), new_mint()
    assert F.claim_plan(_status(creator), creator) == ([], [])
    ixs, labels = F.claim_plan(_status(creator, vault_units=5), creator)
    assert len(ixs) == 1 and labels[0].startswith("pump.collect_creator_fee_v2")
    # PumpSwap fees arrive as wrapped SOL: unwrap only when the creator itself is paying (it must sign the close)
    ixs, labels = F.claim_plan(_status(creator, vault_units=5, amm_units=7), creator)
    assert [str(i.program_id) for i in ixs] == [mods["solrpc"].ATA_PROGRAM, Q.PUMP_AMM, TOKEN, mods["solrpc"].PUMP]
    assert bytes(ixs[2].data) == bytes([9]) and [str(a.pubkey) for a in ixs[2].accounts if a.is_signer] == [creator]
    ixs, labels = F.claim_plan(_status(creator, amm_units=7), other)
    assert len(ixs) == 2 and any("only the creator can unwrap" in x for x in labels)
    assert all(str(a.pubkey) != creator for i in ixs for a in i.accounts if a.is_signer)
    mint, pool, vault = new_mint(), new_mint(), new_mint()
    coins = [{"mint": mint, "creator": creator, "counts": True, "unswept_curve": 3, "unswept_pool": 4,
              "pool": {"address": pool, "quote_vault": vault, "coin_creator": creator}},
             {"mint": new_mint(), "creator": other, "counts": False, "unswept_curve": 9, "unswept_pool": 0, "pool": None}]
    ixs, labels = F.claim_plan(_status(creator, unswept_curve=3, unswept_pool=4, coins=coins), other)
    assert [x.split(" ")[0] for x in labels if not x.startswith("note")] == [
        "pump.sweep_creator_fee", "pump_amm.sweep_creator_fee", "AssociatedToken.CreateIdempotent",
        "pump_amm.collect_coin_creator_fee", "pump.collect_creator_fee_v2"]
    with pytest.raises(ValueError, match="fee-sharing config"):
        F.claim_plan(_status(creator, vault_units=1, is_sharing_config=True), creator)


def test_status_and_plans_from_a_fake_chain(mods):
    F, Q, s = mods["feetools"], mods["quotes"], mods["solrpc"]
    creator, mint, done = new_mint(), new_mint(), new_mint()
    pool_acc, _, quote_vault = pool_account(Q, done, s.WSOL, coin_creator=creator, creator_fees=40)
    wsol_vault = bytearray(165)
    wsol_vault[64:72] = struct.pack("<Q", 700)
    store = {
        creator: {"lamports": 10 ** 9, "owner": DEFAULT, "data": b""},
        s.creator_vault_pda(creator): {"lamports": 650_240 + 500, "owner": DEFAULT, "data": b""},
        s.RENT_SYSVAR: {"lamports": 1, "owner": DEFAULT, "data": struct.pack("<QdB", 5080, 1.0, 50)},
        Q.ata(F.amm_vault_authority(creator), s.WSOL, TOKEN): {"lamports": 1, "owner": TOKEN, "data": bytes(wsol_vault)},
        s.bonding_curve_pda(mint): curve_account(s, creator=creator, creator_fee=30),
        s.bonding_curve_pda(done): curve_account(s, creator=creator, complete=True),
        Q.canonical_pool_pda(done, s.WSOL): pool_acc,
    }
    rpc = FakeRpc(store)
    st = F.status(rpc, creator, mints=[mint, done, new_mint()])
    assert (st["vault_units"], st["amm_units"], st["unswept_curve"], st["unswept_pool"]) == (500, 700, 30, 40)
    assert st["total_units"] == 1270 and "error" in st["coins"][2]
    assert st["deposit"] == 0
    # a vault that does not exist yet: the one-time deposit is reported
    vault = store.pop(s.creator_vault_pda(creator))
    st2 = F.status(rpc, creator, mints=[mint])
    assert (st2["vault_units"], st2["deposit"]) == (0, 650_240)
    store[s.creator_vault_pda(creator)] = vault
    # the rate is whatever the sysvar says; unreadable is an error, not a guess
    assert s.rent_exempt_empty(struct.pack("<QdB", 3480, 2.0, 50)) == 890_880
    for bad in (b"", struct.pack("<QdB", 0, 1.0, 50), struct.pack("<QdB", 5080, float("nan"), 50)):
        with pytest.raises(ValueError, match="rent rate"):
            s.rent_exempt_empty(bad)
    ixs, labels = F.claim_plan(st, creator)
    assert len(ixs) == 6 and labels[-1] == "pump.collect_creator_fee_v2 (530 units)"
    # fee sharing: create + final split in one transaction, signed by the creator only
    ixs, labels, ci = F.share_plan(rpc, creator, mint, [(creator, 5000), (new_mint(), 5000)])
    assert [x.split(" ")[0] for x in labels] == ["pump.sweep_creator_fee", "pump_fees.create_fee_sharing_config",
                                                 "pump_fees.update_fee_shares_v2"]
    assert {str(a.pubkey) for i in ixs for a in i.accounts if a.is_signer} == {creator}
    with pytest.raises(ValueError, match="no fee-sharing config"):
        F.distribute_plan(rpc, creator, mint)
    store[s.bonding_curve_pda(mint)] = curve_account(s, creator=creator, holder=True)
    with pytest.raises(ValueError, match="holder-rewards"):
        F.share_plan(rpc, creator, mint, [(creator, 10_000)])
    with pytest.raises(ValueError, match="not a pump.fun coin"):
        F.coin_info(rpc, new_mint())


# ---- wallet ops --------------------------------------------------------------------------------------
def _tok(mint=None, amount=0, prog=TOKEN22, state="initialized", withheld=0, native=False):
    return {"account": new_mint(), "mint": mint or new_mint(), "amount": amount, "decimals": 6, "ui": amount / 1e6,
            "program": prog, "rent": 2_039_280, "state": state, "is_native": native, "extensions": [], "withheld": withheld}


def test_sweep_sol_sends_everything_but_the_fee(mods):
    ops = mods["ops"]
    owner, dest = new_mint(), new_mint()
    steps = ops.sweep_plan(owner, dest, lamports=1_000_000_000, priority_sol=0.00002)
    assert len(steps) == 1
    ixs, labels, detail = steps[0]
    assert detail == {"kind": "sol", "dest": dest, "lamports": 1_000_000_000 - 5000 - 20_000, "after_tokens": False,
                      "keep_lamports": 0}
    assert bytes(ixs[0].data) == struct.pack("<IQ", 2, 999_975_000)
    assert [(str(a.pubkey), a.is_signer) for a in ixs[0].accounts] == [(owner, True), (dest, False)]
    assert ops.sweep_plan(owner, dest, lamports=10 ** 9, keep_lamports=10 ** 8)[0][2]["lamports"] == 10 ** 9 - 25_000 - 10 ** 8
    with pytest.raises(ValueError, match="nothing to sweep"):
        ops.sweep_plan(owner, dest, lamports=20_000)


def test_sweep_destination_is_checked_and_never_defaulted(mods):
    ops = mods["ops"]
    owner = new_mint()
    for bad in ("", None, "abc", owner):
        with pytest.raises(ValueError):
            ops.sweep_plan(owner, bad, lamports=10 ** 9)
    main = importlib.import_module("launcher.__main__").main
    assert main(["wallet", "sweep", "--wallet", "1"]) == 2           # no --to: refused before anything else


def test_sweep_tokens_then_sol(mods):
    ops, F = mods["ops"], mods["feetools"]
    owner, dest = new_mint(), new_mint()
    held = [_tok(amount=5), _tok(amount=7, prog=TOKEN), _tok(amount=0), _tok(amount=9, state="frozen"),
            _tok(amount=1, native=True), _tok(amount=2, withheld=3)] + [_tok(amount=1) for _ in range(4)]
    steps = ops.sweep_plan(owner, dest, tokens=True, held=held, lamports=10 ** 9)
    kinds = [d["kind"] for _, _, d in steps]
    assert kinds == ["tokens", "tokens", "sol"]                      # 7 movable balances, 4 per transaction
    assert sum(len(d["mints"]) for _, _, d in steps[:2]) == 7
    assert steps[-1][0] == [] and steps[-1][2]["after_tokens"]       # SOL leg is sized later from the live balance
    first = steps[0][0]
    t = held[0]
    assert [str(i.program_id) for i in first[:3]] == [mods["solrpc"].ATA_PROGRAM, TOKEN22, TOKEN22]
    assert bytes(first[1].data) == bytes([12]) + struct.pack("<QB", 5, 6)
    assert [str(a.pubkey) for a in first[1].accounts] == [t["account"], t["mint"], F.ata(dest, t["mint"], TOKEN22), owner]
    assert bytes(first[2].data) == bytes([9])
    all_ix = [i for ixs, _, _ in steps for i in ixs]
    assert sum(1 for i in all_ix if bytes(i.data) == bytes([26, 4])) == 1   # withheld fee harvested before the close
    only = ops.sweep_plan(owner, dest, sol=False, tokens=True, mints=[held[1]["mint"]], held=held)
    assert len(only) == 1 and only[0][2]["mints"] == [held[1]["mint"]]


def test_close_empty_only_touches_empty_accounts(mods):
    ops = mods["ops"]
    owner = new_mint()
    held = [_tok(amount=0), _tok(amount=4), _tok(amount=0, state="frozen"), _tok(amount=0, withheld=8, prog=TOKEN22)]
    steps = ops.close_empty_plan(owner, held)
    assert len(steps) == 1
    ixs, labels, detail = steps[0]
    assert detail["closed"] == [held[0]["account"], held[3]["account"]] and abs(detail["rent_sol"] - 0.00407856) < 1e-9
    assert [bytes(i.data) for i in ixs] == [bytes([9]), bytes([26, 4]), bytes([9])]
    assert [str(a.pubkey) for a in ixs[0].accounts] == [held[0]["account"], owner, owner]
    assert ops.close_empty_plan(owner, [_tok(amount=1)]) == []
    # somebody else may close it, or it has a confidential balance: left out (it would fail the whole tx)
    other = {**_tok(), "close_authority": new_mint()}
    conf = {**_tok(prog=TOKEN22), "extensions": ["confidentialTransferAccount"]}
    mine = {**_tok(), "close_authority": owner}
    steps = ops.close_empty_plan(owner, [other, conf, mine])
    assert len(steps) == 1 and steps[0][2]["closed"] == [mine["account"]]
    assert len(ops.close_empty_plan(owner, [_tok() for _ in range(ops.CLOSE_PER_TX + 1)])) == 2


def test_execute_refuses_without_a_local_wallet_and_plan_handles_nothing(mods):
    ops = mods["ops"]
    with pytest.raises(ValueError, match="unknown wallet"):
        ops.execute(99, [ops.transfer_ix(new_mint(), new_mint(), 1)], ["x"], "sweep")
    assert ops.plan(new_mint(), [], [])["nothing"] is True


# ---- web ---------------------------------------------------------------------------------------------
def test_web_tool_routes_are_gated(mods):
    from fastapi.testclient import TestClient
    server = importlib.import_module("web.server")
    c = TestClient(server.app)
    good = {"origin": f"http://127.0.0.1:{server.PORT}", "x-launch-token": server.TOKEN}
    dest = new_mint()
    for path, body in (("/tools/claim", {"wallet_index": 1, "confirm": "CLAIM"}),
                       ("/tools/close-empty", {"wallet_index": 1, "confirm": "CLOSE"}),
                       ("/tools/sweep", {"wallet_index": 1, "to": dest, "confirm": dest})):
        assert c.post(path, json=body).status_code == 403                                 # no page token
        assert c.post(path, json=body, headers={**good, "origin": "https://evil.example"}).status_code == 403
        assert c.post(path, json=body, headers=good).status_code == 400                   # token ok, unknown wallet
    w = c.post("/wallets/new", json={}, headers=good).json()["wallet"]
    r = c.post("/tools/sweep", json={"wallet_index": w["id"], "to": "not an address"}, headers=good)
    assert r.status_code == 400 and "destination" in r.json()["error"]
    r = c.post("/tools/sweep", json={"wallet_index": w["id"], "to": w["pubkey"]}, headers=good)
    assert r.status_code == 400 and "being swept" in r.json()["error"]
    cfg = c.get("/config").json()
    assert cfg["pairs"][0]["symbol"] == "SOL" and cfg["pairs"][1]["symbol"] == "USDC"
    page = c.get("/").text
    assert 'id="pair"' in page and 'id="sweepTo"' in page and "holder rewards" in page
