"""Offline tests: no network, no real keys, nothing is ever sent.

Run:  python -m pytest -q
"""
from __future__ import annotations

import importlib
import json
import os
import struct
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)


@pytest.fixture()
def mods(tmp_path, monkeypatch):
    """Fresh import of the package against an empty temp data dir, with the network disabled."""
    monkeypatch.setenv("LAUNCHER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LAUNCHER_RPC_URL", "http://127.0.0.1:9")  # discard port: any RPC call fails fast
    monkeypatch.setenv("LAUNCHER_FEE_LAMPORTS", "0")
    monkeypatch.delenv("LAUNCHER_FEE_RECIPIENT", raising=False)
    monkeypatch.delenv("PINATA_JWT", raising=False)
    for name in [m for m in sys.modules if m.split(".")[0] in ("launcher", "web", "radar", "autosell")]:
        del sys.modules[name]
    ns = {n: importlib.import_module(f"launcher.{n}") for n in ("config", "fees", "wallets", "pumptx", "create", "meta")}

    def no_network(*a, **k):
        raise AssertionError("network call in an offline test")
    monkeypatch.setattr(ns["pumptx"].rpc, "call", no_network)
    return ns


def test_offline_build_is_unsigned_v1_create(mods):
    res = mods["create"].build_offline({"name": "Test Coin", "ticker": "TEST"})
    tx, info = res["tx"], res["info"]
    raw = bytes(tx)
    assert raw[0] == 0x81 and info["tx_version"] == 1
    assert tx.n_sig == 2  # dev wallet + mint, nobody else
    assert not tx.signed and raw.endswith(bytes(64 * 2))
    assert info["instructions"] == ["pump.create_v2 (disc d6904cec5f8b31b4)"]
    assert info["fee_hook"]["enabled"] is False
    assert mods["pumptx"].CREATE_V2 + struct.pack("<I", 9) + b"Test Coin" in raw


def test_unsigned_tx_is_never_sent(mods):
    tx = mods["create"].build_offline({"name": "A", "ticker": "A"})["tx"]
    with pytest.raises(ValueError, match="unsigned"):
        mods["pumptx"].send_and_confirm(tx)


def test_validation_limits(mods):
    c = mods["create"]
    with pytest.raises(ValueError):
        c.validate({"name": "", "ticker": "X"})
    with pytest.raises(ValueError):
        c.validate({"name": "x" * 33, "ticker": "X"})
    with pytest.raises(ValueError):
        c.validate({"name": "ok", "ticker": "X" * 14})
    with pytest.raises(ValueError):
        c.check_dev_buy(mods["config"].MAX_DEV_BUY + 0.01)
    v, warn = c.validate({"name": " ok ", "ticker": "$ABC"})
    assert v["name"] == "ok" and v["ticker"] == "ABC" and not warn


def test_fee_hook_is_off_by_default_and_opt_in(mods, monkeypatch):
    fees = mods["fees"]
    payer = "11111111111111111111111111111112"
    assert fees.settings() == {"enabled": False, "lamports": 0, "recipient": None}
    assert fees.fee_instructions(payer) == []
    monkeypatch.setenv("LAUNCHER_FEE_LAMPORTS", "1000")  # amount alone does nothing
    assert fees.fee_instructions(payer) == []
    monkeypatch.setenv("LAUNCHER_FEE_RECIPIENT", "SysvarRent111111111111111111111111111111111")
    ixs = fees.fee_instructions(payer)
    assert len(ixs) == 1 and bytes(ixs[0].data) == struct.pack("<IQ", 2, 1000)
    res = mods["create"].build_offline({"name": "A", "ticker": "A"})
    assert len(res["info"]["instructions"]) == 2 and res["tx"].n_sig == 2
    monkeypatch.setenv("LAUNCHER_FEE_LAMPORTS", str(fees.MAX_FEE_LAMPORTS + 1))
    with pytest.raises(ValueError):
        fees.settings()


def test_wallet_secrets_stay_in_the_local_file(mods, tmp_path):
    w = mods["wallets"]
    pub = w.new("test")
    assert "secret" not in pub and pub["id"] == 1
    assert all("secret" not in r for r in w.rows())
    stored = json.loads((tmp_path / "wallets.json").read_text(encoding="utf-8"))
    assert stored[0]["pubkey"] == pub["pubkey"] and stored[0]["secret"] not in json.dumps(w.rows())
    assert str(w.keypair(1).pubkey()) == pub["pubkey"]


def test_metadata_shape_and_missing_jwt(mods):
    meta = mods["meta"]
    m = meta.build_metadata({"name": "N", "ticker": "T", "description": "d", "website": "https://example.org"}, "ipfs://img")
    assert m == {"name": "N", "symbol": "T", "description": "d", "showName": True, "image": "ipfs://img",
                 "createdOn": "https://pump.fun", "website": "https://example.org"}
    with pytest.raises(meta.MetaError, match="PINATA_JWT"):
        meta.upload_pinata({"name": "N", "ticker": "T"}, (b"x", "image.png", "image/png"))


def test_web_state_changing_routes_are_gated(mods):
    from fastapi.testclient import TestClient
    server = importlib.import_module("web.server")
    c = TestClient(server.app)
    page = c.get("/")
    assert page.status_code == 200 and server.TOKEN in page.text
    assert c.post("/launch", json={"confirm": "LAUNCH"}).status_code == 403
    assert c.post("/wallets/new", json={}).status_code == 403
    good = {"origin": f"http://127.0.0.1:{server.PORT}", "x-launch-token": server.TOKEN}
    assert c.post("/launch", json={}, headers=good).status_code == 400  # token ok, confirm missing
    assert c.post("/launch", json={"confirm": "LAUNCH"}, headers={**good, "origin": "https://evil.example"}).status_code == 403
    r = c.post("/wallets/new", json={"label": "t"}, headers=good).json()
    assert r["ok"] and "secret" not in r["wallet"]
    cfg = c.get("/config").json()
    assert cfg["fee_hook"] is False and cfg["defaults"]["autosell"]["enabled"] is False
    assert "http" not in json.dumps(cfg["rpc"])  # the RPC URL (may embed a key) is never returned


def test_optional_modules_import_without_keys(mods):
    assert hasattr(importlib.import_module("radar.scan"), "main")
    assert hasattr(importlib.import_module("autosell.core"), "do_sell")
