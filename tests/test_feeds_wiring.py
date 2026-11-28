"""Offline tests for the feeds wiring: the web page's feed endpoint and the radar same-post index.

Loopback only, ports chosen by the OS, no credentials, nothing sent.
Run:  python -m pytest -q tests/test_feeds_wiring.py
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import urllib.error
import urllib.request

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

FEED_KEYS = ("X_BEARER_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_API_ID", "TELEGRAM_API_HASH", "FEEDS_WEBHOOK_SECRET",
             "FEEDS_DATA_DIR", "FEEDS_WATCHLIST", "FEEDS_HOST", "FEEDS_ALLOWED_ORIGINS", "ANTHROPIC_API_KEY")
X_URL = "https://x.com/alice/status/1900000000000000002"


@pytest.fixture()
def web(tmp_path, monkeypatch):
    """web.server imported against an empty temp data dir, feed port picked by the OS, no feed keys."""
    monkeypatch.setenv("LAUNCHER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LAUNCHER_RPC_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("FEEDS_PORT", "0")
    for k in FEED_KEYS:
        monkeypatch.delenv(k, raising=False)
    for name in [m for m in sys.modules if m.split(".")[0] in ("launcher", "web", "radar", "autosell")]:
        del sys.modules[name]
    server = importlib.import_module("web.server")
    yield server, tmp_path
    server.stop_feeds()


def get(port: int, path: str, origin: str = ""):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Origin": origin} if origin else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read()), r.headers


def send(port: int, path: str, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def test_feed_stays_off_until_a_source_is_configured(web):
    server, tmp_path = web
    from fastapi.testclient import TestClient
    c = TestClient(server.app)
    view = server.start_feeds()                       # what `python -m web` does at startup
    assert view["running"] is False and view["configured"] == [] and view["error"] == ""
    assert view["watchlist_path"].startswith(str(tmp_path))
    assert c.get("/config").json()["feeds"]["running"] is False
    page = c.get("/").text
    assert 'id="feedEmpty"' in page and "Add a source" in page and "Launch from post" in page
    # the empty state's start button is a page-only action
    assert c.post("/feeds/start", json={}).status_code == 403
    good = {"origin": f"http://127.0.0.1:{server.PORT}", "x-launch-token": server.TOKEN}
    r = c.post("/feeds/start", json={}, headers=good).json()
    assert r["ok"] and r["feeds"]["running"] and r["feeds"]["port"] > 0
    health, _ = get(r["feeds"]["port"], "/health")
    assert health["ok"] and health["sources"]["x"]["state"] == "off" and health["sources"]["webhook"]["state"] == "ok"


def test_feed_starts_with_the_page_when_the_watchlist_has_an_rss_feed(web):
    server, tmp_path = web
    os.makedirs(tmp_path / "feeds")
    # an RSS source on the discard port: configured, but it can never deliver or reach the internet
    (tmp_path / "feeds" / "watchlist.json").write_text(json.dumps({"rss": {"feeds": [{"url": "http://127.0.0.1:9/feed.xml"}]}}))
    view = server.start_feeds()
    assert view["running"] and view["configured"] == ["rss"]
    port = view["port"]
    ui = f"http://127.0.0.1:{server.PORT}"
    posts, headers = get(port, "/posts", origin=ui)   # the page's origin is allowed by default
    assert posts["posts"] == [] and headers["Access-Control-Allow-Origin"] == ui
    with pytest.raises(urllib.error.HTTPError):
        get(port, "/posts", origin="https://evil.example")
    # webhook in -> draft: prefilled form, images under the rights warning, none preselected
    r = send(port, "/webhook/test", {"text": 'They named it "Moon Dog" lol', "author": "alice", "url": X_URL,
                                     "image": "https://img.example.org/a.jpg"})
    assert r["accepted"] == 1
    d, _ = get(port, "/draft?id=" + r["ids"][0])
    assert d["sends_anything"] is False and d["engine"] == "heuristic"
    assert d["form"]["name"] == "Moon Dog" and d["form"]["ticker"] == "MOONDOG" and d["form"]["image_url"] == ""
    assert d["form"]["twitter"] == X_URL and d["images"][0]["url"] == "https://img.example.org/a.jpg"
    assert d["image_rights_warning"]
    assert d["same_post_launches"] is None            # no radar log yet: not looked up
    assert "same_post_count" not in get(port, "/posts")[0]["posts"][0]
    assert server.start_feeds()["port"] == port       # idempotent


def test_radar_rows_are_indexed_by_same_post_key(web, tmp_path):
    import feeds
    samepost = importlib.import_module("radar.samepost")
    log = tmp_path / "radar.jsonl"

    def lookup(key):
        samepost._cache["checked"] = 0                # skip the 2 s re-stat throttle
        return samepost.lookup(key, str(log))

    assert lookup("x:1900000000000000002") is None                                    # no log
    rows = [{"t": 5, "mint": "MintNoLinks", "symbol": "NOPE", "uri": "https://ipfs.io/ipfs/x", "flags": []}]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert lookup("x:1900000000000000002") is None                                    # rows, but none carries a link
    rows += [{"t": 20, "mint": "MintB", "symbol": "MOONDOG", "name": "Moon Dog", "slot0_outside_wallets": 12,
              "flags": ["multi-buyer-tx"], "twitter": "https://twitter.com/alice/status/1900000000000000002?s=20"},
             {"t": 10, "mint": "MintA", "symbol": "DOG", "metadata": {"twitter": X_URL, "website": "https://moondog.example/?utm_source=x"}},
             {"t": 30, "mint": "MintC", "symbol": "ELSE", "links": ["https://t.me/chan/5"]}]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
    got = lookup(feeds.same_post_key(X_URL))
    assert [r["mint"] for r in got] == ["MintA", "MintB"] and got[1]["ticker"] == "MOONDOG" and got[1]["buyers"] == 12
    assert lookup(feeds.same_post_key("https://moondog.example"))[0]["mint"] == "MintA"
    assert lookup("tg:chan/5")[0]["mint"] == "MintC"
    assert lookup("x:1") == []                                                        # looked up, none found


def test_draft_and_post_cards_show_same_post_launches_from_radar(web):
    server, tmp_path = web
    (tmp_path / "radar.jsonl").write_text(json.dumps({"t": 1, "mint": "MintB", "symbol": "MOONDOG", "twitter": X_URL}) + "\n")
    port = server.start_feeds(force=True)["port"]
    ids = send(port, "/webhook/t", [{"text": "Moon Dog is real, they said so", "author": "alice", "url": X_URL},
                                    {"text": "an unrelated story about rates", "author": "wire", "url": "https://news.example.org/a/1"}])["ids"]
    d, _ = get(port, "/draft?id=" + ids[0])
    assert d["same_post_launches"] == [{"mint": "MintB", "ticker": "MOONDOG", "name": None, "launch_ts": 1, "buyers": None,
                                        "peak_mc_sol": None, "flags": []}]
    assert any("already launched" in w for w in d["warnings"])
    assert get(port, "/draft?id=" + ids[1])[0]["same_post_launches"] == []
    counts = {p["id"]: p["same_post_count"] for p in get(port, "/posts")[0]["posts"]}
    assert counts == {ids[0]: 1, ids[1]: 0}
