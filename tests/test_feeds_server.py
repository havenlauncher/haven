"""Offline tests for the local feeds HTTP/SSE endpoint. Loopback only, port chosen by the OS.

Run:  python -m pytest -q tests/test_feeds_server.py
"""
from __future__ import annotations

import http.client
import json
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from feeds.config import Settings  # noqa: E402
from feeds.hub import FeedHub  # noqa: E402
from feeds.models import Media, Post  # noqa: E402
from feeds.server import FeedServer  # noqa: E402
from feeds.watchlist import Watchlist  # noqa: E402

UI = "http://127.0.0.1:8860"
BOT_TOKEN = "123456789:AAFakeBotTokenForTestsOnly_abcdefghijk"


class FakeTelegram:
    name = "telegram"
    status = {"state": "ok", "detail": ""}

    def fetch_file(self, file_id):
        if file_id == "AgACAgLARGE_0001":
            return b"\xff\xd8jpeg", "image/jpeg"
        if file_id == "BQACAgDOCUMENT_01":
            return b"%PDF", "application/pdf"
        if file_id == "AgACAgBROKEN_0001":
            raise RuntimeError(f"GET https://api.telegram.org/file/bot{BOT_TOKEN}/x failed")
        raise KeyError(file_id)


class FakeRunner:
    def __init__(self):
        self.tg = FakeTelegram()

    def adapter(self, name):
        return self.tg if name == "telegram" else None

    def status(self):
        return {"telegram": dict(self.tg.status)}


def make(tmp_path, **env):
    env = {"FEEDS_PORT": "0", "FEEDS_DATA_DIR": str(tmp_path), "TELEGRAM_BOT_TOKEN": BOT_TOKEN, **env}
    settings = Settings.from_env(env)
    wl = Watchlist({"keywords": ["moon"]}, path=settings.watchlist_path)
    hub = FeedHub(wl)
    srv = FeedServer(hub, settings, wl, FakeRunner())
    srv.start()
    return srv, hub


@pytest.fixture()
def app(tmp_path):
    srv, hub = make(tmp_path)
    yield srv, hub
    srv.stop()


def call(srv, method, path, body=None, headers=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    h = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    payload = r.read()
    conn.close()
    ctype = r.getheader("Content-Type") or ""
    return r.status, (json.loads(payload) if ctype.startswith("application/json") else payload), r


def test_health_shows_sources_but_no_secret_values(app):
    srv, _ = app
    status, body, _ = call(srv, "GET", "/health")
    assert status == 200 and body["ok"] and body["configured"]["telegram_bot"] is True
    assert body["sources"]["telegram"]["state"] == "ok" and BOT_TOKEN not in json.dumps(body)


def test_webhook_in_becomes_posts_and_dedupes(app):
    srv, hub = app
    item = {"text": "Moon Dog spotted", "author": "alice", "url": "https://example.org/p/1",
            "image": "https://example.org/a.jpg"}
    status, body, _ = call(srv, "POST", "/webhook/n8n", item)
    assert status == 200 and body["accepted"] == 1 and body["ids"][0].startswith("webhook:n8n:")
    assert call(srv, "POST", "/webhook/n8n", item)[1]["accepted"] == 0                 # same post again
    assert call(srv, "POST", "/webhook", [{"text": "second one entirely"}, {"junk": 1}])[1] == {
        "ok": True, "received": 1, "accepted": 1, "ids": [hub.recent(1)[0].id]}
    status, body, _ = call(srv, "GET", "/posts?limit=10")
    assert [p["text"] for p in body["posts"]] == ["second one entirely", "Moon Dog spotted"]
    first = body["posts"][1]
    assert first["source"] == "webhook" and first["feed"] == "n8n" and first["matched"] == ["keyword:moon"]
    assert first["media_urls"] == ["https://example.org/a.jpg"] and body["last_seq"] == 2
    assert len(call(srv, "GET", "/posts?matched=1")[1]["posts"]) == 1
    assert len(call(srv, "GET", "/posts?after=1")[1]["posts"]) == 1
    assert len(call(srv, "GET", "/posts?q=dog&source=webhook")[1]["posts"]) == 1
    assert call(srv, "GET", "/posts?limit=abc")[0] == 400


def test_webhook_rejects_bad_requests(app):
    srv, hub = app
    assert call(srv, "POST", "/webhook", raw=b"text=hi", headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 415
    assert call(srv, "POST", "/webhook", raw=b"{not json", headers={"Content-Type": "application/json"})[0] == 400
    assert call(srv, "POST", "/webhook", "a string")[0] == 400
    assert call(srv, "POST", "/webhook/bad%20name!", {"text": "x"})[0] == 400
    big = b'{"text": "' + b"a" * (1024 * 1024 + 10) + b'"}'
    assert call(srv, "POST", "/webhook", raw=big, headers={"Content-Type": "application/json"})[0] == 413
    assert call(srv, "GET", "/nope")[0] == 404 and hub.last_seq == 0


def test_browser_origins_and_host_header_are_checked(app):
    srv, hub = app
    post = {"text": "from a web page"}
    assert call(srv, "POST", "/webhook", post, headers={"Origin": "https://evil.example"})[0] == 403
    assert call(srv, "GET", "/posts", headers={"Origin": "https://evil.example"})[0] == 403
    assert call(srv, "GET", "/posts", headers={"Host": "attacker.example"})[0] == 403   # DNS rebinding
    assert hub.last_seq == 0
    status, _, r = call(srv, "GET", "/posts", headers={"Origin": UI})
    assert status == 200 and r.getheader("Access-Control-Allow-Origin") == UI
    status, _, r = call(srv, "OPTIONS", "/draft", headers={"Origin": UI, "Access-Control-Request-Method": "POST"})
    assert status == 204 and "POST" in r.getheader("Access-Control-Allow-Methods")
    assert call(srv, "OPTIONS", "/draft", headers={"Origin": "https://evil.example"})[0] == 403
    assert call(srv, "GET", "/posts")[2].getheader("Access-Control-Allow-Origin") is None


def test_webhook_secret_is_enforced_when_set(tmp_path):
    srv, hub = make(tmp_path, FEEDS_WEBHOOK_SECRET="correct-horse-battery")
    try:
        assert call(srv, "POST", "/webhook", {"text": "no secret"})[0] == 401
        assert call(srv, "POST", "/webhook", {"text": "wrong"}, headers={"X-Feeds-Secret": "nope"})[0] == 401
        assert call(srv, "POST", "/webhook", {"text": "header ok"}, headers={"X-Feeds-Secret": "correct-horse-battery"})[0] == 200
        assert call(srv, "POST", "/webhook/ifttt?secret=correct-horse-battery", {"text": "query ok too"})[0] == 200
        assert call(srv, "GET", "/posts")[0] == 200                # reads stay open on loopback
        assert hub.last_seq == 2
    finally:
        srv.stop()


def test_refuses_to_bind_beyond_loopback_without_a_secret(tmp_path):
    settings = Settings.from_env({"FEEDS_HOST": "0.0.0.0", "FEEDS_PORT": "0", "FEEDS_DATA_DIR": str(tmp_path)})
    with pytest.raises(ValueError):
        FeedServer(FeedHub(), settings)


def test_draft_routes(app):
    srv, hub = app
    hub.publish(Post(source="x", source_id="1900000000000000002", author="alice", text='They call it "Moon Dog"',
                     url="https://x.com/alice/status/1900000000000000002", media=[Media("https://img/a.jpg")]))
    status, d, _ = call(srv, "GET", "/draft?id=x:1900000000000000002")
    assert status == 200 and d["suggestions"][0]["ticker"] == "MOONDOG" and d["sends_anything"] is False
    assert d["same_post_launches"] is None and d["same_post_key"] == "x:1900000000000000002"
    assert d["images"][0]["url"] == "https://img/a.jpg" and d["image_rights_warning"]
    assert call(srv, "POST", "/draft", {"id": "x:1900000000000000002"})[1]["form"]["name"] == "Moon Dog"
    assert call(srv, "POST", "/draft", {"post": d["post"]})[1]["suggestions"] == d["suggestions"]
    pasted = call(srv, "POST", "/draft", {"text": "Project Zephyr is live", "url": "https://t.me/chan/5"})[1]
    assert pasted["links"]["telegram"] == "https://t.me/chan/5" and pasted["suggestions"]
    assert call(srv, "GET", "/draft?id=x:404")[0] == 404
    assert call(srv, "GET", "/draft")[0] == 400 and call(srv, "POST", "/draft", {})[0] == 400
    assert call(srv, "POST", "/draft", [1])[0] == 400


def test_watchlist_read_replace_and_persist(app):
    srv, hub = app
    assert call(srv, "GET", "/watchlist")[1]["keywords"] == ["moon"]
    new = {"keywords": ["zephyr"], "x": {"accounts": ["alice"]}, "mute": {"keywords": ["spam"]}}
    status, body, _ = call(srv, "PUT", "/watchlist", new)
    assert status == 200 and body["x"]["accounts"] == ["alice"]
    assert call(srv, "PUT", "/watchlist", {"x": "nope"})[0] == 400
    with open(srv.settings.watchlist_path, encoding="utf-8") as f:
        assert json.load(f)["keywords"] == ["zephyr"]
    call(srv, "POST", "/webhook", {"text": "zephyr rising"})
    call(srv, "POST", "/webhook", {"text": "spam spam spam"})
    posts = call(srv, "GET", "/posts")[1]["posts"]
    assert len(posts) == 1 and posts[0]["matched"] == ["keyword:zephyr"]              # applied without a restart


def read_event(fp):
    """Next SSE event as {field: value}; comments and the retry preamble are skipped."""
    event = {}
    while True:
        line = fp.readline().decode("utf-8")
        assert line, "stream closed"
        line = line.rstrip("\n")
        if line.startswith(":") or line.startswith("retry:"):
            continue
        if line == "":
            if event:
                return event
            continue
        k, _, v = line.partition(": ")
        event[k] = v


def test_sse_stream_pushes_new_posts_and_replays_after_seq(app):
    srv, hub = app
    hub.publish(Post(source="rss", source_id="old", author="wire", text="published before anyone connected"))
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    conn.request("GET", "/stream", headers={"Origin": UI})
    r = conn.getresponse()
    assert r.status == 200 and r.getheader("Content-Type").startswith("text/event-stream")
    assert r.getheader("Access-Control-Allow-Origin") == UI
    call(srv, "POST", "/webhook/script", {"text": "live moon post", "author": "bob"})
    ev = read_event(r.fp)
    data = json.loads(ev["data"])
    assert ev["event"] == "post" and ev["id"] == "2"
    assert (data["text"], data["author"], data["matched"]) == ("live moon post", "bob", ["keyword:moon"])
    conn.close()

    hub.publish(Post(source="rss", source_id="third", author="wire", text="third post while disconnected"))
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    conn.request("GET", "/stream", headers={"Last-Event-ID": "1"})       # EventSource reconnect
    r = conn.getresponse()
    assert [read_event(r.fp)["id"], read_event(r.fp)["id"]] == ["2", "3"]
    conn.close()
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    conn.request("GET", "/stream?after=0")                               # replay everything in memory
    r = conn.getresponse()
    assert [read_event(r.fp)["id"] for _ in range(3)] == ["1", "2", "3"]
    conn.close()
    assert call(srv, "GET", "/stream", headers={"Origin": "https://evil.example"})[0] == 403


def test_telegram_media_is_proxied_without_exposing_the_token(app):
    srv, _ = app
    status, body, r = call(srv, "GET", "/media/telegram/AgACAgLARGE_0001")
    assert status == 200 and body == b"\xff\xd8jpeg" and r.getheader("Content-Type") == "image/jpeg"
    assert r.getheader("X-Content-Type-Options") == "nosniff"
    assert call(srv, "GET", "/media/telegram/BQACAgDOCUMENT_01")[0] == 415           # images only
    assert call(srv, "GET", "/media/telegram/AgACAgUNKNOWN_001")[0] == 404
    status, body, _ = call(srv, "GET", "/media/telegram/AgACAgBROKEN_0001")
    assert status == 502 and BOT_TOKEN not in json.dumps(body)
    assert call(srv, "GET", "/media/telegram_user/1/2")[0] == 404                     # source not running
