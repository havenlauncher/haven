"""A send that was not seen to land is unconfirmed, not failed: it can still land. Offline."""
import json

import pytest
from launcher import create, pumptx as T


class Tx:
    signed, signature = True, "Sig111"
    def __bytes__(self): return b"x"


class Clock:
    def __init__(self): self.t = 0.0
    def time(self): return self.t
    def sleep(self, s): self.t += s


@pytest.fixture
def net(monkeypatch):
    """status() decides what the node says; send() what the relay says."""
    c, calls = Clock(), {"status": lambda n: None, "send": lambda: None, "n": 0}
    monkeypatch.setattr(T.time, "time", c.time)
    monkeypatch.setattr(T.time, "sleep", c.sleep)
    def call(method, params=None, **kw):
        if method == "sendTransaction":
            return calls["send"]()
        assert method == "getSignatureStatuses"
        calls["n"] += 1
        return {"value": [calls["status"](calls["n"])]}
    monkeypatch.setattr(T.rpc, "call", call)
    return calls


def boom(*a):
    raise RuntimeError("rpc timeout")


def test_never_seen_is_unconfirmed_and_says_not_to_resend(net):
    ok, sig, e = T.send_and_confirm(Tx())
    assert not ok and sig == "Sig111" and T.is_unconfirmed(e)
    assert "may still land" in e and "Do not send again" in e


def test_a_status_error_after_sending_does_not_escape(net):
    net["status"] = boom
    ok, _, e = T.send_and_confirm(Tx())
    assert not ok and T.is_unconfirmed(e)


def test_a_status_error_is_retried_until_it_is_seen(net):
    net["status"] = lambda n: boom() if n < 4 else {"confirmationStatus": "confirmed", "err": None}
    assert T.send_and_confirm(Tx()) == (True, "Sig111", None)


def test_a_relay_error_is_not_proof_that_nothing_was_sent(net):
    net["send"] = boom
    ok, _, e = T.send_and_confirm(Tx())
    assert not ok and T.is_unconfirmed(e) and "rpc timeout" in e


def test_failed_on_chain_is_a_failure_not_unconfirmed(net):
    net["status"] = lambda n: {"confirmationStatus": "confirmed", "err": {"InstructionError": [0, "Custom"]}}
    ok, _, e = T.send_and_confirm(Tx())
    assert not ok and e and not T.is_unconfirmed(e)


def test_reading_the_result():
    assert T.is_unconfirmed(None) is False and T.is_unconfirmed('{"InstructionError": [0, "x"]}') is False


@pytest.mark.parametrize("e,back", [(None, False), ('{"InstructionError": [0, "x"]}', True), ("unconfirmed", False)])
def test_a_mint_goes_back_to_the_pool_only_after_a_proven_failure(e, back):
    e = T.unconfirmed("Sig111", None) if e == "unconfirmed" else e
    assert create.mint_is_unused(ok=e is None, error=e) is back


def test_wording_never_calls_an_unconfirmed_send_failed():
    assert T.outcome(True, None) == "OK"
    assert T.outcome(False, "x") == "FAILED x"
    assert "FAILED" not in T.outcome(False, T.unconfirmed("Sig111", None))


def test_an_unconfirmed_launch_counts_as_having_used_its_wallet(monkeypatch, tmp_path):
    log = tmp_path / "launches.jsonl"
    rows = [{"event": "launch", "ok": False, "unconfirmed": True, "wallet": "A"}, {"event": "launch", "ok": False, "wallet": "B"}]
    log.write_text(chr(10).join(json.dumps(r) for r in rows), encoding="utf-8")
    monkeypatch.setattr(create.config, "LAUNCH_LOG", str(log))
    assert set(create.launched_wallets()) == {"A"}
