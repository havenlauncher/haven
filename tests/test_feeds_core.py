"""Offline tests for the feeds core: Post model, dedupe, watchlists, launch drafts, settings.

Run:  python -m pytest -q tests/test_feeds_core.py
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from feeds.config import Settings, redact  # noqa: E402
from feeds.draft import (RIGHTS_WARNING, attach_same_post_launches, draft_from_text, heuristic,  # noqa: E402
                         launch_draft, same_post_key, ticker_for)
from feeds.hub import FeedHub, State  # noqa: E402
from feeds.models import Media, Post, PostRef, canonical_key, parse_ts, strip_html  # noqa: E402
from feeds.runner import build_adapters  # noqa: E402
from feeds.watchlist import Watchlist, validate  # noqa: E402


def post(**kw) -> Post:
    kw.setdefault("source", "x")
    kw.setdefault("source_id", "1")
    return Post(**kw)


# ------------------------------------------------------------------ model
def test_post_dict_has_the_normalised_fields_and_round_trips():
    p = post(author="alice", text="hi", url="https://x.com/alice/status/123456", ts=5.0,
             media=[Media("https://img/a.jpg"), Media("https://v/a.mp4", "video", "https://img/t.jpg")],
             quoted=PostRef("quote", "bob", "orig", "https://x.com/bob/status/99999", [Media("https://img/q.jpg")]),
             reply_to=PostRef("reply", "carol", "parent"))
    d = p.to_dict()
    for key in ("source", "author", "text", "media_urls", "url", "ts", "quoted", "reply_to"):
        assert key in d
    assert d["id"] == "x:1" and d["media_urls"] == ["https://img/a.jpg", "https://v/a.mp4"]
    assert d["quoted"]["media_urls"] == ["https://img/q.jpg"] and d["reply_to"]["author"] == "carol"
    json.dumps(d)                                             # plain JSON all the way down
    again = Post.from_dict(d)
    assert again.to_dict() | {"received_ts": 0} == d | {"received_ts": 0}


def test_canonical_key_collapses_url_variants():
    same = ["https://x.com/alice/status/1900000000000000002", "https://twitter.com/alice/status/1900000000000000002?s=20",
            "https://mobile.twitter.com/alice/statuses/1900000000000000002", "https://x.com/i/web/status/1900000000000000002",
            "https://nitter.example/alice/status/1900000000000000002#m", "https://fxtwitter.com/alice/status/1900000000000000002"]
    assert {canonical_key(u) for u in same} == {"x:1900000000000000002"}
    assert canonical_key("https://t.me/s/SomeChan/55") == canonical_key("https://t.me/somechan/55") == "tg:somechan/55"
    assert canonical_key("http://www.Example.org/a/?utm_source=x&id=3#top") == "url:https://example.org/a?id=3"
    assert canonical_key("") == "" and canonical_key("https://evil.example/alice/status/1900000000000000002").startswith("url:")


def test_parse_ts_and_strip_html():
    assert parse_ts(1795629600) == parse_ts(1795629600000) == parse_ts("1795629600") == 1795629600.0
    assert parse_ts("2026-11-25T18:00:00Z") == parse_ts("Wed, 25 Nov 2026 18:00:00 GMT") == 1795629600.0
    assert parse_ts("yesterday-ish") == 0.0 and parse_ts(None) == 0.0
    assert strip_html("<p>a &amp; b</p><p>c<br>d</p><style>p{}</style>") == "a & b\nc\nd"


# ------------------------------------------------------------------ hub / dedupe
def test_hub_dedupes_by_id_by_post_url_and_by_fingerprint():
    hub = FeedHub()
    a = post(source_id="1900000000000000002", author="alice", text="gm, new thing dropping friday for real",
             url="https://x.com/alice/status/1900000000000000002")
    assert hub.publish(a) and a.seq == 1
    assert not hub.publish(post(source_id="1900000000000000002", text="same id"))
    bridge = post(source="rss", source_id="abc", author="alice", text="different words",
                  url="https://nitter.example/alice/status/1900000000000000002#m")
    assert not hub.publish(bridge)                             # same post through an RSS bridge
    relay = post(source="webhook", source_id="zzz", author="@Alice",
                 text="GM, new thing dropping FRIDAY for real https://t.co/x")
    assert not hub.publish(relay)                              # same author + same words, no URL
    other = post(source="webhook", source_id="yyy", author="bob", text="gm, new thing dropping friday for real")
    assert hub.publish(other)                                  # another author saying it is a new post
    assert hub.counts == {"published": 2, "duplicate": 3, "filtered": 0}
    assert [p.id for p in hub.recent()] == ["webhook:yyy", "x:1900000000000000002"]
    assert hub.get("webhook:yyy") is other


def test_hub_recent_filters_ring_buffer_and_subscribers():
    hub = FeedHub(max_posts=3)
    q = hub.subscribe()
    seen = []
    hub.on_post(seen.append)
    hub.on_post(lambda p: 1 / 0)                               # a broken callback must not stop the feed
    for i in range(5):
        hub.publish(post(source="rss" if i % 2 else "x", source_id=str(i), author=f"a{i}", text=f"unique text number {i} here"))
    assert [p.source_id for p in hub.recent()] == ["4", "3", "2"] and hub.get("x:0") is None
    assert [p.source_id for p in hub.recent(source="rss")] == ["3"]
    assert [p.source_id for p in hub.recent(q="number 4")] == ["4"]
    assert [p.source_id for p in hub.recent(after=3)] == ["4", "3"]
    assert len(seen) == 5 and q.qsize() == 5
    hub.unsubscribe(q)
    hub.publish(post(source_id="9", text="after unsubscribe nothing is queued"))
    assert q.qsize() == 5


def test_state_persists_cursors(tmp_path):
    path = str(tmp_path / "sub" / "feeds_state.json")
    s = State(path)
    s.set("x", "since", {"user:42": "100"})
    s.save()
    assert State(path).get("x", "since") == {"user:42": "100"}
    with open(path, "w") as f:
        f.write("{corrupt")
    assert State(path).get("x", "since") is None               # a bad file is ignored, not fatal


# ------------------------------------------------------------------ watchlist
WL = {"keywords": ["tariff"], "mute": {"accounts": ["SpamBot"], "keywords": ["giveaway"]},
      "groups": {"politics": {"accounts": {"x": ["@Senator"], "telegram": ["polchan"]}, "keywords": ["election"]}},
      "x": {"accounts": ["Alice"], "keywords": ["$MOON", "rate cut"]},
      "telegram": {"chats": ["@News_Chan"]},
      "rss": {"feeds": ["https://example.org/feed.xml"], "require_keyword": True}}


def test_watchlist_accounts_and_keywords_are_per_source():
    wl = Watchlist(WL)
    assert wl.accounts("x") == ["alice", "senator"]
    assert wl.accounts("telegram") == ["news_chan", "polchan"]
    assert wl.keywords("x") == ["tariff", "$MOON", "rate cut"] and wl.keywords("rss") == ["tariff"]
    assert wl.section("rss")["feeds"] == [{"url": "https://example.org/feed.xml"}]


def test_watchlist_matching_tags_mutes_and_requires():
    wl = Watchlist(WL)
    keep, m = wl.apply(post(author="Alice", text="A rate cut is coming, $MOON holders"))
    assert keep and m == ["account:alice", "keyword:$moon", "keyword:rate cut"]
    assert wl.apply(post(author="x", text="moonshot and tariffs"))[1] == []        # whole words only
    assert wl.apply(post(author="senator", text="hello"))[1] == ["account:senator", "group:politics"]
    assert wl.apply(post(author="x", text="the ELECTION is near"))[1] == ["group:politics"]
    assert wl.apply(post(author="spambot", text="tariff"))[0] is False             # muted account
    assert wl.apply(post(author="alice", text="huge GIVEAWAY"))[0] is False        # muted keyword
    assert wl.apply(post(source="rss", author="wire", text="nothing relevant"))[0] is False   # require_keyword
    assert wl.apply(post(source="rss", author="wire", text="new tariff announced"))[0] is True
    quoted = post(author="x", text="lol", quoted=PostRef("quote", "y", "tariff news"))
    assert wl.apply(quoted)[1] == ["keyword:tariff"]                               # quoted text counts
    assert wl.apply(post(source="telegram", author="someone", feed="News_Chan", text="hi"))[1] == ["account:news_chan"]


def test_watchlist_validation_save_load_and_live_replace(tmp_path):
    for bad in ([], {"x": []}, {"keywords": "tariff"}, {"groups": {"g": {"accounts": {"myspace": ["a"]}}}},
                {"rss": {"feeds": ["ftp://example.org/x"]}}, {"surprise": 1}):
        with pytest.raises(ValueError):
            validate(bad)
    path = str(tmp_path / "watchlist.json")
    wl = Watchlist(WL, path=path)
    wl.save()
    loaded = Watchlist.load(path)
    assert loaded.data == wl.data
    v = loaded.version
    loaded.replace({"x": {"accounts": ["bob"]}})
    assert loaded.accounts("x") == ["bob"] and loaded.version == v + 1
    assert Watchlist.load(str(tmp_path / "missing.json")).accounts("x") == []
    hub = FeedHub(Watchlist({"mute": {"keywords": ["airdrop"]}}))
    assert not hub.publish(post(text="free airdrop for everyone today")) and hub.counts["filtered"] == 1


def test_example_watchlist_is_valid():
    with open(os.path.join(REPO, "feeds", "watchlist.example.json"), encoding="utf-8") as f:
        validate(json.load(f))


# ------------------------------------------------------------------ launch draft
def test_ticker_rule_matches_the_launcher():
    assert ticker_for("Moon Dog") == "MOONDOG" and ticker_for("Operation Moonshot") == "OM"
    assert ticker_for("thirteen chars") == "THIRTEENCHARS" and ticker_for("!!!") == ""


def test_heuristic_names_come_from_the_post():
    out = heuristic('BREAKING: "Operation Moonshot" confirmed by NASA, launch Friday $MOON #SpaceRace https://t.co/x')
    names = [s["name"] for s in out]
    assert names[0] == "MOON" and "Operation Moonshot" in names and len(out) <= 5
    assert all(len(s["name"]) <= 32 and 0 < len(s["ticker"]) <= 13 and s["ticker"].isalnum() for s in out)
    assert "https://" not in out[0]["description"]
    assert heuristic("") == [] and heuristic("https://t.co/onlyalink") == []


def test_launch_draft_carries_images_with_rights_warning_links_and_radar_placeholder(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)     # no key: names are the heuristic, no network
    def no_network(*a, **k):
        raise AssertionError("a draft must not touch the network")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    p = post(source_id="1900000000000000002", author="alice", text='They named it "Moon Dog" lol',
             url="https://x.com/alice/status/1900000000000000002", links=["https://moondog.example/"],
             media=[Media("https://img/a.jpg"), Media("https://v/a.mp4", "video", "https://img/frame.jpg"),
                    Media("https://v/nopreview.mp4", "video")],
             quoted=PostRef("quote", "bob", "original pic", "https://x.com/bob/status/1899999999999999000",
                            [Media("https://img/q.jpg"), Media("https://img/a.jpg")]))
    d = launch_draft(p)
    assert d["draft"] is True and d["sends_anything"] is False and d["engine"] == "heuristic"
    assert d["suggestions"][0] == {"name": "Moon Dog", "ticker": "MOONDOG", "description": 'They named it "Moon Dog" lol'}
    assert [(i["url"], i["source"], i["kind"]) for i in d["images"]] == [
        ("https://img/a.jpg", "post", "photo"), ("https://img/frame.jpg", "post", "video_frame"),
        ("https://img/q.jpg", "quoted", "photo")]                 # post first, deduped, videos via their frame
    assert d["images"][2]["from_author"] == "bob" and all(i["rights"] for i in d["images"])
    assert d["image_rights_warning"] == RIGHTS_WARNING and RIGHTS_WARNING in d["warnings"]
    assert any("endorse" in w for w in d["warnings"])
    assert d["links"] == {"twitter": "https://x.com/alice/status/1900000000000000002", "telegram": "",
                          "website": "https://moondog.example/"}
    assert d["form"]["name"] == "Moon Dog" and d["form"]["image_url"] == ""   # no image is preselected
    assert d["form"]["twitter"] == d["links"]["twitter"]
    assert d["same_post_launches"] is None and d["same_post_key"] == "x:1900000000000000002"
    assert "quoting @bob: original pic" in d["narrative"] and d["post"]["id"] == p.id
    json.dumps(d)


def test_draft_for_telegram_and_rss_posts_and_no_image_case():
    tg = post(source="telegram", source_id="-1001:5", author="chan", text="Project Zephyr goes live",
              url="https://t.me/chan/5", media=[Media("/media/telegram/AgACAgLARGE_0001")])
    d = launch_draft(tg)
    assert d["links"]["telegram"] == "https://t.me/chan/5" and d["images"][0]["local"] is True
    assert d["same_post_key"] == "tg:chan/5"
    rss = post(source="rss", source_id="g", author="wire", text="Central bank cuts rates", url="https://news.example.org/a/1")
    d = launch_draft(rss)
    assert d["links"]["website"] == "https://news.example.org/a/1" and d["image_rights_warning"] == ""
    assert any("no image" in w for w in d["warnings"])


def test_radar_tie_in_is_filled_later_without_mutating_the_draft():
    d = draft_from_text("Moon Dog is real", url="https://twitter.com/alice/status/1900000000000000002", author="alice",
                        images=["https://img/a.jpg"])
    assert d["post"]["id"] == "x:1900000000000000002" and d["same_post_launches"] is None
    assert same_post_key("https://x.com/alice/status/1900000000000000002") == d["same_post_key"]
    filled = attach_same_post_launches(d, [{"mint": "ExampleMint111", "ticker": "MOONDOG", "launch_ts": 1, "buyers": 12}])
    assert filled["same_post_launches"][0]["ticker"] == "MOONDOG" and d["same_post_launches"] is None
    assert any("already launched" in w for w in filled["warnings"])
    assert attach_same_post_launches(d, [])["same_post_launches"] == []            # looked up, none found
    with pytest.raises(ValueError):
        draft_from_text("")


def test_draft_names_come_from_the_launcher_suggester(monkeypatch):
    """One suggester for Prepare and for drafts: heuristic without a key, the model with one."""
    import feeds.draft as draft_mod
    suggest = draft_mod.suggest
    assert draft_mod.heuristic is suggest.heuristic and draft_mod.ticker_for is suggest.ticker_for
    p = post(author="alice", text='They named it "Moon Dog" lol', media=[Media("https://img/a.jpg"), Media("/media/telegram/x")])
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(suggest, "claude", lambda *a: pytest.fail("no key: the model must not be called"))
    assert launch_draft(p)["engine"] == "heuristic"
    seen = {}

    def fake_model(body, images):
        seen.update(body=body, images=images)
        return [{"name": "Moon Dog", "ticker": "MOONDOG", "description": "A dog was named."}]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setattr(suggest, "claude", fake_model)
    d = launch_draft(p)
    assert d["engine"] == suggest.MODEL and d["form"]["name"] == "Moon Dog" and d["form"]["image_url"] == ""
    assert "@alice" in seen["body"] and seen["images"][0] == "https://img/a.jpg"

    def broken(*a):
        raise RuntimeError("model down")
    monkeypatch.setattr(suggest, "claude", broken)
    d = launch_draft(p)                                         # falls back, says so, still a draft
    assert d["engine"] == "heuristic" and d["suggestions"][0]["name"] == "Moon Dog"
    assert any("used heuristic" in w for w in d["warnings"]) and d["sends_anything"] is False


# ------------------------------------------------------------------ settings / wiring
ENV = {"X_BEARER_TOKEN": "AAAAsecretbearer", "TELEGRAM_BOT_TOKEN": "123:secretbot", "FEEDS_WEBHOOK_SECRET": "hunter2hunter2",
       "X_FEED_MODE": "POLL", "X_DAILY_POST_CAP": "50", "LAUNCHER_PORT": "9000", "FEEDS_DATA_DIR": "/tmp/feeds-test"}


def test_settings_from_env_never_expose_values():
    s = Settings.from_env(ENV)
    assert (s.x_mode, s.x_daily_post_cap, s.port, s.host) == ("poll", 50, 8861, "127.0.0.1")
    assert s.allowed_origins == ["http://127.0.0.1:9000", "http://localhost:9000"]
    assert s.watchlist_path.endswith("watchlist.json") and s.state_path.endswith("feeds_state.json")
    blob = json.dumps(s.public())
    assert not any(v in blob for v in ("AAAAsecretbearer", "123:secretbot", "hunter2hunter2"))
    assert s.public()["x"] is True and s.public()["telegram_user"] is False
    assert redact("token AAAAsecretbearer leaked", s.secrets()) == "token *** leaked"
    empty = Settings.from_env({})
    assert empty.x_bearer_token == "" and empty.x_mode == "auto" and empty.x_daily_post_cap == 500


def test_build_adapters_only_for_sources_with_credentials():
    adapters, skipped = build_adapters(Settings.from_env({}), Watchlist(), State())
    assert [a.name for a in adapters] == ["rss"]
    assert set(skipped) == {"x", "telegram", "telegram_user"} and "X_BEARER_TOKEN" in skipped["x"]
    adapters, skipped = build_adapters(Settings.from_env(ENV), Watchlist(), State())
    assert [a.name for a in adapters] == ["x", "telegram", "rss"] and adapters[0].mode == "poll"


def test_module_is_standalone_and_uses_no_scraping_surface():
    """feeds/ may use the launcher's settings and suggester and nothing else of it (no transaction
    code, no web, radar or autosell), and must only talk to official API hosts."""
    hosts = set()
    for name in os.listdir(os.path.join(REPO, "feeds")):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(REPO, "feeds", name), encoding="utf-8") as f:
            src = f.read()
        assert not re.search(r"^\s*(from|import)\s+(web|radar|autosell)\b", src, re.M), name
        for mod, what in re.findall(r"^\s*(?:from|import)\s+(launcher[\w.]*)(?:\s+import\s+(\w+))?", src, re.M):
            assert mod in ("launcher.config", "launcher.suggest") or (mod, what) == ("launcher", "suggest"), (name, mod, what)
        assert not re.search(r"(?i)\b(auth_token|ct0|guest_token|x-csrf-token|selenium|playwright)\b", src), name
        hosts |= set(re.findall(r'"https://([a-z0-9.-]+)', src))
    assert hosts <= {"api.x.com", "api.telegram.org", "t.me", "x.com", "my.telegram.org", "example.org"}, hosts
