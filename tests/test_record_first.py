"""A launch is written down before it is sent: closing the program while it waits cannot free its
wallet or its mint for a second launch. Offline: nothing is built for real and nothing is sent."""
import json

import pytest
from solders.keypair import Keypair

from launcher import create, pumptx as T


class Quote:
    symbol, mint, is_sol = "SOL", "So11111111111111111111111111111111111111112", True


class Opts:
    quote, creator = Quote(), None
    def public(self): return {}


class Tx:
    signed, signature = True, "SigFirst"


@pytest.fixture
def setup(monkeypatch, tmp_path):
    log = tmp_path / "launches.jsonl"
    monkeypatch.setattr(create.config, "LAUNCH_LOG", str(log))
    monkeypatch.setattr(create.config, "data_dir", lambda: str(tmp_path))
    wallet = {"id": 1, "pubkey": "DevWallet1"}
    monkeypatch.setattr(create.wallets, "rows", lambda: [wallet])
    monkeypatch.setattr(create.wallets, "keypair", lambda i: Keypair())
    mint = Keypair()
    pool = {"back": []}
    monkeypatch.setattr(create.grind, "pop", lambda: mint)
    monkeypatch.setattr(create.grind, "push_back", lambda kp: pool["back"].append(kp))
    monkeypatch.setattr(create.T.rpc, "call", lambda *a, **k: {"value": None})
    info = {"simulated_payer": "dev wallet", "ok": True, "fee_hook": None}
    b = {"opts": Opts(), "probe": None, "extra_atas": [], "cu_limit": 100_000}
    monkeypatch.setattr(create, "build_and_simulate", lambda *a, **k: {"info": info, "v": {"name": "N", "ticker": "T"}, "build": b, "tx": None})
    monkeypatch.setattr(create, "check_dev_buy", lambda d, q: d)
    monkeypatch.setattr(create.T, "build", lambda *a, **k: (Tx(), None))
    return {"log": log, "pool": pool, "mint": mint}


def lines(log):
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_the_record_exists_before_the_bytes_leave(setup, monkeypatch):
    seen = {}
    def send(tx):
        seen["rows"] = lines(setup["log"])
        return True, tx.signature, None
    monkeypatch.setattr(create.T, "send_and_confirm", send)
    create.launch({}, 1, "https://x/meta.json")
    assert len(seen["rows"]) == 1 and seen["rows"][0]["sending"] and seen["rows"][0]["unconfirmed"]
    assert seen["rows"][0]["sig"] == "SigFirst"


def test_closed_while_waiting_the_wallet_and_mint_stay_used(setup, monkeypatch):
    def send(tx):
        raise KeyboardInterrupt  # the user closes the program during the wait
    monkeypatch.setattr(create.T, "send_and_confirm", send)
    with pytest.raises(KeyboardInterrupt):
        create.launch({}, 1, "https://x/meta.json")
    assert "DevWallet1" in create.launched_wallets()
    assert setup["pool"]["back"] == []
    with pytest.raises(ValueError, match="already launched"):
        create.launch({}, 1, "https://x/meta.json")
    assert T.is_unconfirmed(create.log_rows()[0]["error"])


def test_an_error_after_the_record_keeps_the_mint_out_of_the_pool(setup, monkeypatch):
    monkeypatch.setattr(create.T, "send_and_confirm", lambda tx: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        create.launch({}, 1, "https://x/meta.json")
    assert setup["pool"]["back"] == [] and "DevWallet1" in create.launched_wallets()


@pytest.mark.parametrize("result,used,back", [((True, "SigFirst", None), True, False),
                                               ((False, "SigFirst", '{"InstructionError": [0, "x"]}'), False, True)])
def test_the_result_replaces_the_first_row(setup, monkeypatch, result, used, back):
    monkeypatch.setattr(create.T, "send_and_confirm", lambda tx: result)
    create.launch({}, 1, "https://x/meta.json")
    assert len(lines(setup["log"])) == 2
    rows = create.log_rows()
    assert len(rows) == 1 and "sending" not in rows[0] and rows[0]["ok"] is result[0]
    assert ("DevWallet1" in create.launched_wallets()) is used
    assert (setup["pool"]["back"] == [setup["mint"]]) is back


def test_no_record_no_send(setup, monkeypatch):
    sent = []
    monkeypatch.setattr(create.T, "send_and_confirm", lambda tx: sent.append(tx))
    def full(row):
        raise OSError("disk full")
    monkeypatch.setattr(create, "record", full)
    with pytest.raises(OSError):
        create.launch({}, 1, "https://x/meta.json")
    assert sent == []


