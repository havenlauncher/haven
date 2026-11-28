"""Offline tests for the radar's block0 analysis. Synthetic transactions only: no network, no keys.

Run:  python -m pytest -q
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

DEV, A, B, C = "DevWallet", "WalletA", "WalletB", "WalletC"
SLOT0 = 1000
SOL = 10 ** 9
TOK = 10 ** 6            # token base units per token
DEC4 = 1796342400.0      # 2026-12-04 00:00:00 UTC


def buy(user, sol, tokens_m):
    return {"user": user, "is_buy": True, "sol_amount": int(sol * SOL), "token_amount": int(tokens_m * 1e6 * TOK)}


def sell(user, sol, tokens_m):
    return {**buy(user, sol, tokens_m), "is_buy": False}


def tx(sig, slot, signers, trades):
    return {"sig": sig, "slot": slot, "signers": signers, "trades": trades}


@pytest.fixture()
def block0(tmp_path, monkeypatch):
    monkeypatch.setenv("LAUNCHER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LAUNCHER_RPC_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("BLOCK0_FEE_BPS", raising=False)
    for name in [m for m in sys.modules if m.split(".")[0] in ("launcher", "web", "radar", "autosell")]:
        del sys.modules[name]
    return importlib.import_module("radar.block0")


def test_dev_only_launch_is_not_exposed(block0):
    b = block0.analyze(DEV, SLOT0, [tx("create", SLOT0, [DEV, "Mint"], [buy(DEV, 0.9, 30)]),
                                    tx("later", SLOT0 + 1, [A], [buy(A, 2, 50)])])
    assert b["block0_fee_exposed"] is False and b["wallets"] == []
    assert b["outside_wallets"] == 0 and b["outside_sol"] == 0 and b["outside_pct_supply"] == 0
    assert b["dev_buy_sol"] == 0.9 and b["dev_pct_supply"] == 3.0
    assert b["cosigned_with_dev"] is False
    assert b["fee_bps"] is None and b["fee_rate"] == "rate TBA" and b["est_fee_sol"] is None
    assert "no non-dev buys" in block0.summary(b)
    json.dumps(b)  # plain JSON


def test_outside_buys_in_the_creation_slot(block0):
    txs = [
        tx("create", SLOT0, [DEV, "Mint"], [buy(DEV, 1, 30)]),
        tx("snipe1", SLOT0, [A], [buy(A, 2, 60)]),
        tx("snipe2", SLOT0, [A], [buy(A, 1, 20)]),              # same wallet again: summed
        tx("snipe3", SLOT0, [B], [buy(B, 0.5, 10), sell(B, 0.1, 2)]),  # sells are not counted
        tx("block1", SLOT0 + 1, [C], [buy(C, 5, 100)]),         # next slot: not block0
    ]
    b = block0.analyze(DEV, SLOT0, txs)
    assert b["block0_fee_exposed"] is True
    assert [w["wallet"] for w in b["wallets"]] == [A, B]         # largest first
    assert b["wallets"][0] == {"wallet": A, "buys": 2, "sol": 3.0, "tokens": 80e6, "pct_supply": 8.0,
                               "cosigned_with_dev": False}
    assert b["outside_wallets"] == 2 and b["outside_buy_txs"] == 3
    assert b["outside_sol"] == 3.5 and b["outside_pct_supply"] == 9.0
    assert b["cosigned_with_dev"] is False and b["cosigned_wallets"] == 0
    assert b["est_fee_sol"] is None and "rate TBA" in block0.summary(b)


def test_dev_cosigned_block0_buys(block0):
    txs = [
        tx("bundle", SLOT0, [DEV, "Mint", A, B], [buy(DEV, 1, 30), buy(A, 4, 100), buy(B, 4, 90)]),
        tx("organic", SLOT0, [C], [buy(C, 0.2, 4)]),
    ]
    b = block0.analyze(DEV, SLOT0, txs)
    assert b["cosigned_with_dev"] is True and b["cosigned_wallets"] == 2
    assert {w["wallet"]: w["cosigned_with_dev"] for w in b["wallets"]} == {A: True, B: True, C: False}
    assert b["outside_buy_txs"] == 2 and b["outside_sol"] == 8.2 and b["dev_buy_sol"] == 1.0
    assert "co-signed with dev" in block0.summary(b)


def test_fee_rate_from_config(block0, monkeypatch):
    assert block0.fee_bps() is None                              # default: unset -> rate TBA
    monkeypatch.setenv("BLOCK0_FEE_BPS", "50")
    assert block0.fee_bps() == 50 and block0.rate_label(50) == "0.50%"
    txs = [tx("create", SLOT0, [DEV, "Mint"], [buy(DEV, 1, 30)]), tx("s", SLOT0, [A], [buy(A, 4, 100)])]
    b = block0.analyze(DEV, SLOT0, txs, bps=block0.fee_bps(), created_at=DEC4 + 60)
    assert b["fee_bps"] == 50 and b["fee_rate"] == "0.50%" and b["est_fee_sol"] == 0.02   # dev buy excluded
    assert b["fee_in_effect"] is True and "est. 0.0200 SOL" in block0.summary(b)
    early = block0.analyze(DEV, SLOT0, txs, bps=50, created_at=DEC4 - 60)
    assert early["fee_in_effect"] is False and "not yet in effect" in block0.summary(early)
    assert block0.analyze(DEV, SLOT0, txs, bps=0)["est_fee_sol"] == 0
    for bad in ("abc", "-1", "10001", "0.5"):
        monkeypatch.setenv("BLOCK0_FEE_BPS", bad)
        with pytest.raises(ValueError):
            block0.fee_bps()


def test_reprice_logged_rows_and_partial_data(block0):
    txs = [tx("s", SLOT0, [A], [buy(A, 2, 50)])]
    b = block0.analyze(DEV, SLOT0, txs, complete=False)
    assert b["complete"] is False and block0.summary(b).endswith("partial data")
    assert block0.reprice(b, None) is b
    r = block0.reprice(b, 100)
    assert r["fee_rate"] == "1.00%" and r["est_fee_sol"] == 0.02 and b["est_fee_sol"] is None
    assert block0.analyze(DEV, SLOT0, txs, total_supply=5 * 10 ** 14)["outside_pct_supply"] == 10.0


def test_scanner_writes_block0_into_the_log_row(block0, tmp_path, monkeypatch, capsys):
    """backfill_and_score with a fake RPC: the row and the report carry the block0 fields."""
    scan = importlib.import_module("radar.scan")
    raw = {
        "create": tx("create", SLOT0, [DEV, "Mint"], [buy(DEV, 1, 30)]),
        "bundle": tx("bundle", SLOT0, [DEV, A, B], [buy(A, 3, 80), buy(B, 3, 70)]),
        "late": tx("late", SLOT0 + 5, [C], [buy(C, 1, 10)]),
    }

    def fake_call(method, params):
        if method == "getSignaturesForAddress":   # newest first, like the RPC
            return [{"signature": k, "slot": raw[k]["slot"], "err": None} for k in ("late", "bundle", "create")]
        if method == "getTransaction":
            r = raw[params[0]]
            return {"version": 1, "slot": r["slot"], "_trades": r["trades"],
                    "transaction": {"message": {"accountKeys": [{"pubkey": p, "signer": True} for p in r["signers"]]}}}
        raise AssertionError(f"unexpected RPC call {method}")

    def fake_events(t):
        return [{"event": "TradeEvent", "mint": "Mint", "virtual_sol_reserves": 31 * SOL,
                 "virtual_token_reserves": 10 ** 15, **e} for e in t["_trades"]]

    monkeypatch.setattr(scan, "call", fake_call)
    monkeypatch.setattr(scan.s, "tx_events", fake_events)
    monkeypatch.setattr(scan, "LOG", str(tmp_path / "radar.jsonl"))
    ev = {"mint": "Mint", "user": DEV, "bonding_curve": "Curve", "symbol": "T", "name": "T", "uri": "ipfs://x",
          "token_total_supply": 10 ** 15}
    coin = scan.Coin(ev, SLOT0 + 1, DEC4 + 5, "create", ["bundle6"])   # websocket slot is off by one on purpose
    scan.backfill_and_score(coin, types.SimpleNamespace(block0_fee_bps=None))

    row = json.loads((tmp_path / "radar.jsonl").read_text(encoding="utf-8"))
    b = row["block0"]
    assert coin.slot0 == SLOT0 and b["slot"] == SLOT0             # corrected from the create signature
    assert row["block0_fee_exposed"] is True and "block0-outside-buy" in row["flags"]
    assert b["complete"] is True and b["outside_wallets"] == 2 and b["outside_sol"] == 6.0
    assert b["outside_pct_supply"] == 15.0 and b["cosigned_with_dev"] is True and b["fee_rate"] == "rate TBA"
    assert "block0: 2 non-dev wallets bought 6.000 SOL / 15.00% supply" in capsys.readouterr().out

    monkeypatch.setenv("BLOCK0_FEE_BPS", "25")
    scan.report(as_json=True)
    out = json.loads(capsys.readouterr().out)
    assert out["block0_fee_exposed"] is True and out["block0"]["est_fee_sol"] == 0.015
    scan.report()
    text = capsys.readouterr().out
    assert "block0 fee exposed" in text and "0.25%" in text


def test_launcher_notice_and_dev_wallet_only(block0):
    create = importlib.import_module("launcher.create")
    assert create.BLOCK0_NOTICE == ("Buying from other wallets in the creation block pays pump's block0 fee from "
                                    "Dec 4. Buy from your dev wallet, transparently.")
    res = create.build_offline({"name": "A", "ticker": "A"})
    assert res["tx"].n_sig == 2                                  # dev wallet + mint: no other buyer can sign

    main = importlib.import_module("launcher.__main__")
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert main.main(["create", "--name", "A", "--ticker", "A", "--offline"]) == 0
    assert create.BLOCK0_NOTICE in buf.getvalue()

    from fastapi.testclient import TestClient
    server = importlib.import_module("web.server")
    c = TestClient(server.app)
    assert c.get("/config").json()["block0_notice"] == create.BLOCK0_NOTICE
    assert "block0Notice" in c.get("/").text
