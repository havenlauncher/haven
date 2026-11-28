"""Offline tests for the feed source adapters: synthetic payloads in the documented shapes of the
X API v2, the Telegram Bot API, RSS/Atom and webhook JSON. No network, no real credentials.

Run:  python -m pytest -q tests/test_feeds_adapters.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from feeds.base import AdapterError  # noqa: E402
from feeds.hub import State  # noqa: E402
from feeds.models import canonical_key  # noqa: E402
from feeds.rss import RssAdapter, parse_feed  # noqa: E402
from feeds.telegram_bot import TelegramBotAdapter, chat_allowed, merge_albums, parse_update  # noqa: E402
from feeds.telegram_user import TelegramUserAdapter, message_to_post  # noqa: E402
from feeds.watchlist import Watchlist  # noqa: E402
from feeds.webhook import post_from_json, posts_from_body  # noqa: E402
from feeds.x_api import RULE_TAG, XAdapter, build_rules, or_chunks, parse_payload  # noqa: E402

TOKEN = "AAAAAAAAAAAAAAAAAAAAAFakeBearerTokenForTests"
BOT_TOKEN = "123456789:AAFakeBotTokenForTestsOnly_abcdefghijk"
NOW = 1_795_000_000.0


# ------------------------------------------------------------------ fake HTTP
class Resp:
    def __init__(self, status=200, body=None, headers=None, lines=None, content=b""):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self._lines = lines or []
        self.content = content
        self.text = json.dumps(body) if body is not None else ""
        self.closed = False

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_lines(self):
        yield from self._lines

    def close(self):
        self.closed = True


class Http:
    """Scripted stand-in for requests.Session. `routes`: [(method, url substring, Resp | callable)]."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append(SimpleNamespace(method=method, url=url, **kw))
        for m, frag, resp in self.routes:
            if m == method and frag in url:
                return resp(self.calls[-1]) if callable(resp) else resp
        raise AssertionError(f"unexpected request in an offline test: {method} {url}")

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def of(self, frag):
        return [c for c in self.calls if frag in c.url]


# ================================================================== X API v2
X_TIMELINE = {
    "data": [
        {"id": "1900000000000000002", "author_id": "42", "created_at": "2026-11-25T18:00:05.000Z",
         "text": "Tom &amp; Jerry are back https://t.co/aaa https://t.co/pic",
         "entities": {"urls": [
             {"url": "https://t.co/aaa", "expanded_url": "https://example.org/story"},
             {"url": "https://t.co/pic", "expanded_url": "https://x.com/alice/status/1900000000000000002/photo/1",
              "media_key": "3_1"}]},
         "attachments": {"media_keys": ["3_1"]},
         "referenced_tweets": [{"type": "quoted", "id": "1899999999999999000"}]},
        {"id": "1900000000000000001", "author_id": "42", "created_at": "2026-11-25T18:00:00.000Z",
         "text": "short version…",
         "note_tweet": {"text": "the full long-form version of the post, well past 280 characters"}},
    ],
    "includes": {
        "users": [{"id": "42", "username": "alice", "name": "Alice A"},
                  {"id": "77", "username": "bob", "name": "Bob B"}],
        "media": [{"media_key": "3_1", "type": "photo", "url": "https://pbs.twimg.com/media/one.jpg"},
                  {"media_key": "7_9", "type": "video", "preview_image_url": "https://pbs.twimg.com/thumb.jpg",
                   "variants": [{"content_type": "application/x-mpegURL", "url": "https://video/x.m3u8"},
                                {"content_type": "video/mp4", "bit_rate": 632000, "url": "https://video/low.mp4"},
                                {"content_type": "video/mp4", "bit_rate": 2176000, "url": "https://video/hi.mp4"}]}],
        "tweets": [{"id": "1899999999999999000", "author_id": "77", "text": "the original claim",
                    "attachments": {"media_keys": ["7_9"]}}],
    },
    "meta": {"newest_id": "1900000000000000002", "oldest_id": "1900000000000000001", "result_count": 2},
}


def test_x_parse_timeline_post_with_quote_media_and_links():
    posts = parse_payload(X_TIMELINE, feed="@alice")
    assert [p.source_id for p in posts] == ["1900000000000000002", "1900000000000000001"]
    p = posts[0]
    assert (p.source, p.author, p.author_name, p.feed) == ("x", "alice", "Alice A", "@alice")
    assert p.text == "Tom & Jerry are back https://example.org/story"   # unescaped, t.co expanded, media link gone
    assert p.url == "https://x.com/alice/status/1900000000000000002"
    assert p.media_urls == ["https://pbs.twimg.com/media/one.jpg"]
    assert p.links == ["https://example.org/story"]
    assert abs(p.ts - 1795629605.0) < 1
    q = p.quoted
    assert (q.kind, q.author, q.text) == ("quote", "bob", "the original claim")
    assert q.url == "https://x.com/bob/status/1899999999999999000"
    assert q.media[0].kind == "video" and q.media[0].url == "https://video/hi.mp4"   # best mp4 variant
    assert q.media[0].preview_url == "https://pbs.twimg.com/thumb.jpg"
    assert posts[1].text.startswith("the full long-form version")               # note_tweet wins


def test_x_parse_repost_uses_original_text_and_media():
    payload = {"data": [{"id": "1900000000000000010", "author_id": "42", "text": "RT @bob: the original cl…",
                         "referenced_tweets": [{"type": "retweeted", "id": "1899999999999999000"}]}],
               "includes": X_TIMELINE["includes"]}
    p = parse_payload(payload)[0]
    assert p.quoted.kind == "repost" and p.text == "the original claim"
    assert p.media and p.media[0].preview_url == "https://pbs.twimg.com/thumb.jpg"
    assert p.ts > 1_600_000_000          # no created_at: derived from the snowflake id


def test_x_parse_reply_when_parent_was_not_expanded_and_stream_shape():
    line = {"data": {"id": "1900000000000000020", "author_id": "42", "text": "agreed",
                     "referenced_tweets": [{"type": "replied_to", "id": "1899999999999999555"}]},
            "includes": {"users": [{"id": "42", "username": "alice"}]},
            "matching_rules": [{"id": "1", "tag": f"{RULE_TAG}:accounts:0"}]}
    p = parse_payload(line)[0]           # stream lines carry `data` as an object, not a list
    assert p.reply_to.kind == "reply" and p.reply_to.url == "https://x.com/i/status/1899999999999999555"
    assert p.quoted is None
    assert parse_payload({"meta": {"result_count": 0}}) == []


def test_x_rules_are_chunked_tagged_and_skip_bad_handles():
    accounts = [f"user{i:04d}" for i in range(200)] + ["not a handle!", "way_too_long_for_a_handle"]
    rules = build_rules(accounts, ["breaking news", "$MOON", "tariff"])
    acc = [r for r in rules if ":accounts:" in r["tag"]]
    assert len(acc) > 1 and all(len(r["value"]) <= 1024 for r in rules)
    joined = " ".join(r["value"] for r in acc)
    assert joined.count("from:") == 200 and "not a handle" not in joined
    kw = [r for r in rules if ":keywords:" in r["tag"]]
    assert kw[0]["value"] == '("breaking news" OR $MOON OR tariff) -is:retweet'
    assert all(r["tag"].startswith(RULE_TAG) for r in rules)
    assert or_chunks(["x" * 600], 512) == []       # a term that cannot fit is dropped, not truncated


def _x(routes, wl=None, **kw):
    http = Http(routes)
    wl = Watchlist(wl or {"x": {"accounts": ["Alice"]}})
    kw.setdefault("mode", "poll")
    a = XAdapter(TOKEN, wl, State(), session=http, clock=lambda: NOW, **kw)
    return a, http


USERS_BY = Resp(body={"data": [{"id": "42", "username": "Alice"}]})


def test_x_poll_resolves_once_then_uses_since_id_and_bearer_header():
    a, http = _x([("GET", "/2/users/by", USERS_BY), ("GET", "/2/users/42/tweets", Resp(body=X_TIMELINE))])
    posts = a.poll()
    assert len(posts) == 2
    first = http.of("/2/users/42/tweets")[0]
    assert first.headers["Authorization"] == f"Bearer {TOKEN}"
    assert "since_id" not in first.params and first.params["start_time"].endswith("Z")   # no history replay
    assert first.params["exclude"] == "replies"
    a._due.clear()
    a.poll()
    second = http.of("/2/users/42/tweets")[1]
    assert second.params["since_id"] == "1900000000000000002" and "start_time" not in second.params
    assert len(http.of("/2/users/by")) == 1                     # the user lookup is cached (it is billed)
    assert a.state.get("x", "budget")["posts"] == 4 and a.state.get("x", "budget")["user_lookups"] == 1
    assert all(c.url.startswith("https://api.x.com/2/") for c in http.calls)   # official API host only


def test_x_poll_respects_per_target_interval():
    a, http = _x([("GET", "/2/users/by", USERS_BY), ("GET", "/2/users/42/tweets", Resp(body=X_TIMELINE))])
    a.poll()
    a.poll()
    assert len(http.of("/2/users/42/tweets")) == 1


def test_x_daily_cap_pauses_reads():
    a, http = _x([("GET", "/2/users/by", USERS_BY), ("GET", "/2/users/42/tweets", Resp(body=X_TIMELINE))],
                 daily_post_cap=2)
    assert len(a.poll()) == 2
    a._due.clear()
    assert a.poll() == []
    assert a.status["state"] == "paused" and len(http.of("/2/users/42/tweets")) == 1
    assert a.budget_left() == 0


def test_x_429_backs_off_until_reset_without_calling_again():
    limited = Resp(status=429, body={"title": "Too Many Requests"},
                   headers={"x-rate-limit-remaining": "0", "x-rate-limit-reset": str(int(NOW) + 300)})
    a, http = _x([("GET", "/2/users/by", USERS_BY), ("GET", "/2/users/42/tweets", limited)])
    with pytest.raises(AdapterError) as e:
        a.poll()
    assert e.value.status == 429 and 295 <= e.value.retry_after <= 305
    a._due.clear()
    with pytest.raises(AdapterError):
        a.poll()
    assert len(http.of("/2/users/42/tweets")) == 1              # second attempt never left the machine


def test_x_401_is_fatal_and_never_leaks_the_token():
    a, _ = _x([("GET", "/2/users/by", Resp(status=401, body={"title": "Unauthorized", "detail": f"bad {TOKEN}"}))])
    with pytest.raises(AdapterError) as e:
        a.poll()
    assert e.value.fatal
    stop = threading.Event()
    a.run(lambda p: None, stop)           # returns by itself on a fatal error
    assert a.status["state"] == "stopped" and TOKEN not in json.dumps(a.status)


def test_x_network_error_text_is_not_echoed():
    def boom(call):
        raise RuntimeError(f"connection failed for Bearer {TOKEN}")
    a, _ = _x([("GET", "/2/users/by", boom)])
    with pytest.raises(AdapterError) as e:
        a.poll()
    assert TOKEN not in str(e.value)


def test_x_falls_back_to_basic_expansions_on_400():
    def tweets(call):
        if "referenced_tweets.id.attachments.media_keys" in call.params["expansions"]:
            return Resp(status=400, body={"errors": [{"message": "The `expansions` query parameter value is invalid"}]})
        return Resp(body=X_TIMELINE)
    a, http = _x([("GET", "/2/users/by", USERS_BY), ("GET", "/2/users/42/tweets", tweets)])
    assert len(a.poll()) == 2 and len(http.of("/2/users/42/tweets")) == 2


def test_x_list_polling_dedupes_locally():
    a, http = _x([("GET", "/2/lists/555/tweets", Resp(body=X_TIMELINE))], wl={"x": {"lists": ["555"]}},
                 fresh_seconds=10 ** 9)
    assert len(a.poll()) == 2
    a._due.clear()
    assert a.poll() == []                  # same page again: nothing new


def test_x_sync_rules_only_touches_its_own_rules():
    have = {"data": [{"id": "1", "value": "from:olduser", "tag": f"{RULE_TAG}:accounts:0"},
                     {"id": "2", "value": "cats has:images", "tag": "my-other-app"},
                     {"id": "3", "value": "from:alice", "tag": f"{RULE_TAG}:accounts:1"}]}
    posted = []

    def rules_post(call):
        posted.append(call.json)
        return Resp(status=201, body={"data": [{"id": "9"}], "meta": {"summary": {"created": 1}}})
    a, _ = _x([("GET", "/2/tweets/search/stream/rules", Resp(body=have)),
               ("POST", "/2/tweets/search/stream/rules", rules_post)])
    want = build_rules(["alice", "carol"], [])
    assert want[0]["value"] == "from:alice OR from:carol"
    out = a.sync_rules(want)
    assert out == {"added": 1, "deleted": 2}
    assert posted[0] == {"delete": {"ids": ["1", "3"]}}         # rule 2 belongs to another app: untouched
    assert posted[1] == {"add": want}


def test_x_stream_emits_posts_and_skips_keepalives():
    line = json.dumps({"data": X_TIMELINE["data"][0], "includes": X_TIMELINE["includes"],
                       "matching_rules": [{"id": "9", "tag": f"{RULE_TAG}:accounts:0"}]}).encode()
    stream = Resp(lines=[b"", line, b"", b"not json", line])
    a, http = _x([("GET", "/2/tweets/search/stream/rules", Resp(body={"data": []})),
                  ("POST", "/2/tweets/search/stream/rules", Resp(status=201, body={"data": [{"id": "9"}]})),
                  ("GET", "/2/tweets/search/stream", stream)], mode="stream")
    got = []
    a.stream_once(got.append, threading.Event())
    assert [p.source_id for p in got] == ["1900000000000000002"] * 2    # the hub dedupes, not the adapter
    assert got[0].feed == "stream" and stream.closed
    assert http.of("/2/tweets/search/stream")[-1].stream is True


def test_x_auto_mode_falls_back_to_polling_when_stream_is_refused():
    refused = Resp(status=403, body={"title": "Forbidden", "detail": "not enrolled for this endpoint"})
    a, http = _x([("GET", "/2/tweets/search/stream/rules", refused), ("GET", "/2/users/by", USERS_BY),
                  ("GET", "/2/users/42/tweets", Resp(body=X_TIMELINE))], mode="auto")
    assert a.stream_active and a.poll() == []          # while the stream is expected, accounts are not polled
    a.stream_loop(lambda p: None, threading.Event())   # returns: stream unavailable
    assert a.stream_active is False and "polling instead" in a.status["detail"]
    assert len(a.poll()) == 2


def test_x_only_its_own_keywords_are_sent_to_x():
    """A top-level keyword tags posts; it must never become a billed X-wide search."""
    wl = {"keywords": ["tariff"], "x": {"keywords": ["moon dog"]}}
    a, http = _x([("GET", "/2/tweets/search/recent", Resp(body={"meta": {"result_count": 0}}))], wl=wl)
    assert [r["value"] for r in a._wanted_rules()] == ['("moon dog") -is:retweet']
    assert a.poll() == []
    assert [c.params["query"] for c in http.calls] == ['("moon dog") -is:retweet']
    b, http_b = _x([], wl={"keywords": ["tariff"]})
    assert b._wanted_rules() == [] and b.poll() == [] and http_b.calls == []


def test_x_requires_a_token():
    with pytest.raises(ValueError):
        XAdapter("", Watchlist())


# ================================================================== Telegram Bot API
TG_CHANNEL_PHOTO = {"update_id": 1001, "channel_post": {
    "message_id": 55, "date": int(NOW) - 5,
    "chat": {"id": -1001234567890, "type": "channel", "title": "Example News", "username": "example_news"},
    "photo": [{"file_id": "AgACAgSMALL_0001", "width": 90, "height": 60},
              {"file_id": "AgACAgLARGE_0001", "width": 1280, "height": 853}],
    "caption": "Big announcement, details here",
    "caption_entities": [{"type": "text_link", "offset": 22, "length": 4, "url": "https://example.org/details"}]}}

TG_GROUP_REPLY = {"update_id": 1002, "message": {
    "message_id": 9, "date": int(NOW) - 4,
    "chat": {"id": -1009876543210, "type": "supergroup", "title": "Private Alpha"},
    "from": {"id": 5, "is_bot": False, "first_name": "Dana", "username": "dana_d"},
    "text": "this is the one",
    "forward_origin": {"type": "channel", "date": int(NOW) - 60, "message_id": 700,
                       "chat": {"id": -1001111111111, "type": "channel", "username": "source_chan"}},
    "reply_to_message": {"message_id": 7, "date": int(NOW) - 90,
                         "chat": {"id": -1009876543210, "type": "supergroup", "title": "Private Alpha"},
                         "from": {"id": 6, "first_name": "Eli"}, "text": "which coin?"}}}


def test_telegram_channel_post_with_photo():
    p = parse_update(TG_CHANNEL_PHOTO)
    assert (p.source, p.author, p.author_name, p.feed) == ("telegram", "example_news", "Example News", "example_news")
    assert p.text == "Big announcement, details here" and p.ts == int(NOW) - 5
    assert p.url == "https://t.me/example_news/55" and p.source_id == "-1001234567890:55"
    assert p.media_urls == ["/media/telegram/AgACAgLARGE_0001"]          # largest size, local path, no token
    assert p.links == ["https://example.org/details"]


def test_telegram_group_message_reply_and_forward_context():
    p = parse_update(TG_GROUP_REPLY)
    assert p.author == "dana_d" and p.feed == "Private Alpha"
    assert p.url == "https://t.me/c/9876543210/9"                         # private chat link form
    assert (p.reply_to.kind, p.reply_to.author, p.reply_to.text) == ("reply", "Eli", "which coin?")
    assert p.reply_to.url == "https://t.me/c/9876543210/7"
    assert (p.quoted.kind, p.quoted.author, p.quoted.url) == ("forward", "source_chan", "https://t.me/source_chan/700")


def test_telegram_ignores_non_content_updates():
    assert parse_update({"update_id": 1, "my_chat_member": {}}) is None
    assert parse_update({"update_id": 2, "message": {"message_id": 3, "chat": {"id": 1},
                                                     "new_chat_members": [{"id": 9}]}}) is None
    assert parse_update({"update_id": 3, "edited_channel_post": TG_CHANNEL_PHOTO["channel_post"]}) is None


def test_telegram_album_is_merged_into_one_post():
    def part(mid, fid, caption=None):
        m = {"message_id": mid, "date": int(NOW), "media_group_id": "777",
             "chat": {"id": -1001, "type": "channel", "username": "chan"},
             "photo": [{"file_id": fid, "width": 10, "height": 10}]}
        if caption:
            m["caption"] = caption
        return parse_update({"update_id": mid, "channel_post": m})
    merged = merge_albums([part(1, "AgACAgFILE_AAAA"), part(2, "AgACAgFILE_BBBB", "the caption"), part(3, "AgACAgFILE_CCCC")])
    assert len(merged) == 1 and len(merged[0].media) == 3 and merged[0].text == "the caption"


def test_telegram_chat_filter():
    chat = {"id": -1001234567890, "username": "Example_News", "title": "Example News"}
    assert chat_allowed(chat, [])
    assert chat_allowed(chat, ["example_news"]) and chat_allowed(chat, ["-1001234567890"])
    assert not chat_allowed(chat, ["someone_else"])


def _tg(routes, wl=None, state=None):
    http = Http(routes)
    return TelegramBotAdapter(BOT_TOKEN, Watchlist(wl or {}), state or State(), session=http,
                              clock=lambda: NOW), http


def test_telegram_poll_advances_offset_filters_chats_and_drops_backlog():
    old = json.loads(json.dumps(TG_CHANNEL_PHOTO))
    old["update_id"], old["channel_post"]["message_id"], old["channel_post"]["date"] = 1000, 54, int(NOW) - 86400
    updates = Resp(body={"ok": True, "result": [old, TG_CHANNEL_PHOTO, TG_GROUP_REPLY]})
    a, http = _tg([("GET", "/getUpdates", updates)], wl={"telegram": {"chats": ["@example_news"]}})
    posts = a.poll()
    assert [p.source_id for p in posts] == ["-1001234567890:55"]          # other chat + day-old backlog dropped
    assert a.state.get("telegram", "offset") == 1003
    assert "offset" not in http.calls[0].params
    assert json.loads(http.calls[0].params["allowed_updates"]) == ["message", "channel_post"]
    a.poll()
    assert http.calls[1].params["offset"] == 1003
    assert http.calls[0].url == f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"   # official Bot API


def test_telegram_errors_are_explained_and_never_contain_the_token():
    conflict = Resp(status=409, body={"ok": False, "error_code": 409,
                                      "description": "Conflict: terminated by other getUpdates request"})
    a, _ = _tg([("GET", "/getUpdates", conflict)])
    with pytest.raises(AdapterError) as e:
        a.poll()
    assert e.value.status == 409 and "dedicated" in str(e.value)

    def boom(call):
        raise ConnectionError(f"HTTPSConnectionPool: Max retries exceeded with url: /bot{BOT_TOKEN}/getUpdates")
    b, _ = _tg([("GET", "/getUpdates", boom)])
    with pytest.raises(AdapterError) as e:
        b.poll()
    assert BOT_TOKEN not in str(e.value)

    c, _ = _tg([("GET", "/getUpdates", Resp(status=401, body={"ok": False, "error_code": 401,
                                                               "description": "Unauthorized"}))])
    c.run(lambda p: None, threading.Event())
    assert c.status["state"] == "stopped" and BOT_TOKEN not in json.dumps(c.status)


def test_telegram_fetch_file_validates_id_and_downloads():
    a, http = _tg([("GET", "/getFile", Resp(body={"ok": True, "result": {"file_path": "photos/file_1.jpg"}})),
                   ("GET", "/file/bot", Resp(content=b"\xff\xd8jpegbytes"))])
    data, ctype = a.fetch_file("AgACAgLARGE_0001")
    assert data.startswith(b"\xff\xd8") and ctype == "image/jpeg"
    with pytest.raises(ValueError):
        a.fetch_file("../../etc/passwd")


# ================================================================== Telethon (optional, duck-typed)
def test_telethon_message_to_post_without_telethon_installed():
    from datetime import datetime, timezone
    chat = SimpleNamespace(id=1234567890, username="some_channel", title="Some Channel")
    msg = SimpleNamespace(id=321, message="channel says hi https://example.org/x", chat_id=-1001234567890,
                          date=datetime.fromtimestamp(NOW, timezone.utc), post=True, photo=object(),
                          video=None, gif=None, fwd_from=SimpleNamespace(from_name="Origin"),
                          reply_to=SimpleNamespace(reply_to_msg_id=300),
                          entities=[SimpleNamespace(url="https://example.org/hidden")])
    p = message_to_post(msg, chat)
    assert (p.source, p.author, p.feed, p.ts) == ("telegram_user", "some_channel", "some_channel", NOW)
    assert p.url == "https://t.me/some_channel/321" and p.reply_to.url == "https://t.me/some_channel/300"
    assert p.media_urls == ["/media/telegram_user/-1001234567890/321"]
    assert p.links == ["https://example.org/x", "https://example.org/hidden"]
    assert p.quoted.kind == "forward" and p.quoted.author == "Origin"
    assert message_to_post(SimpleNamespace(id=1, message="", chat_id=1, date=None), chat) is None


def test_telethon_adapter_needs_credentials_and_reports_missing_package():
    with pytest.raises(ValueError):
        TelegramUserAdapter("", "", "sess", Watchlist())
    try:
        import telethon  # noqa: F401
    except ImportError:
        a = TelegramUserAdapter("12345", "0123456789abcdef0123456789abcdef", "sess", Watchlist())
        a.run(lambda p: None, threading.Event())
        assert a.status["state"] == "stopped" and "pip install telethon" in a.status["detail"]


# ================================================================== RSS / Atom
RSS2 = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:media="http://search.yahoo.com/mrss/">
<channel><title>Example Wire</title><link>https://news.example.org/</link>
<item>
  <title>Central bank surprises markets</title>
  <link>https://news.example.org/a/1?utm_source=rss</link>
  <guid isPermaLink="false">wire-1</guid>
  <pubDate>Wed, 25 Nov 2026 18:00:00 GMT</pubDate>
  <dc:creator>Jo Reporter</dc:creator>
  <description>Short summary.</description>
  <content:encoded><![CDATA[<p>Rates were cut <b>today</b>.</p><img src="/img/chart.png"><script>x()</script>]]></content:encoded>
  <enclosure url="https://news.example.org/img/lead.jpg" type="image/jpeg" length="1"/>
  <media:group><media:content url="https://news.example.org/v/clip.mp4" type="video/mp4"/></media:group>
</item>
<item><title>Older story</title><link>https://news.example.org/a/0</link>
  <pubDate>Mon, 23 Nov 2026 08:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
  <title>Example Blog</title>
  <entry>
    <title>Shipping v2</title>
    <link rel="self" href="https://blog.example.org/api/2"/>
    <link rel="alternate" href="/posts/2"/>
    <id>tag:blog.example.org,2026:2</id>
    <updated>2026-11-25T18:00:00Z</updated>
    <author><name>Sam Dev</name></author>
    <summary type="html">&lt;p&gt;We shipped it.&lt;/p&gt;</summary>
    <media:thumbnail url="https://blog.example.org/t/2.png"/>
  </entry>
</feed>"""

BRIDGE = """<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>someone / @someone</title>
<item><title>gm, new thing dropping friday</title><dc:creator>@someone</dc:creator>
<description><![CDATA[<p>gm, new thing dropping friday</p>]]></description>
<pubDate>Wed, 25 Nov 2026 18:00:00 GMT</pubDate>
<guid>https://nitter.example/someone/status/1900000000000000002#m</guid>
<link>https://nitter.example/someone/status/1900000000000000002#m</link></item></channel></rss>"""


def test_rss2_item_with_html_body_enclosure_and_media():
    posts, title = parse_feed(RSS2, feed_url="https://news.example.org/feed.xml", name="wire")
    assert title == "Example Wire" and len(posts) == 2
    p = posts[0]
    assert (p.source, p.author, p.feed) == ("rss", "Jo Reporter", "wire")
    assert p.text == "Central bank surprises markets\n\nRates were cut today."      # script dropped, tags stripped
    assert p.url == "https://news.example.org/a/1?utm_source=rss"
    assert abs(p.ts - 1795629600) < 1
    assert p.media_urls == ["https://news.example.org/img/lead.jpg", "https://news.example.org/v/clip.mp4",
                            "https://news.example.org/img/chart.png"]              # relative img resolved
    assert [m.kind for m in p.media] == ["photo", "video", "photo"]
    assert posts[1].text == "Older story" and posts[1].author == "wire"


def test_atom_entry():
    posts, title = parse_feed(ATOM, feed_url="https://blog.example.org/atom.xml")
    p = posts[0]
    assert title == "Example Blog" and p.author == "Sam Dev" and p.feed == "Example Blog"
    assert p.url == "https://blog.example.org/posts/2"                               # rel=alternate, resolved
    assert p.text == "Shipping v2\n\nWe shipped it." and p.media_urls == ["https://blog.example.org/t/2.png"]
    assert abs(p.ts - 1795629600) < 1


def test_bridge_feed_does_not_repeat_title_and_maps_to_the_x_post():
    p = parse_feed(BRIDGE, feed_url="https://nitter.example/someone/rss")[0][0]
    assert p.text == "gm, new thing dropping friday" and p.author == "someone"
    assert canonical_key(p.url) == "x:1900000000000000002"     # dedupes against the X API copy of the post


def test_rss_rejects_entities_and_non_feeds():
    with pytest.raises(ValueError):
        parse_feed('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel/></rss>')
    with pytest.raises(ValueError):
        parse_feed("<html><body>login required</body></html>")
    with pytest.raises(ValueError):
        parse_feed("definitely not xml")


def test_rss_adapter_first_run_fresh_only_then_conditional_get():
    feed_url = "https://news.example.org/feed.xml"
    now = [1795629600.0 + 60]
    seen_headers = []

    def serve(call):
        seen_headers.append(call.headers)
        if call.headers.get("If-None-Match") == '"v1"':
            return Resp(status=304)
        return Resp(content=RSS2.encode(), headers={"ETag": '"v1"', "Last-Modified": "Wed, 25 Nov 2026 18:00:00 GMT"})
    http = Http([("GET", feed_url, serve), ("GET", "https://broken.example/", Resp(status=500))])
    wl = Watchlist({"rss": {"feeds": [{"url": "https://broken.example/rss", "name": "broken"},
                                      {"url": feed_url, "name": "wire", "poll_seconds": 30}]}})
    a = RssAdapter(wl, State(), session=http, clock=lambda: now[0])
    posts = a.poll()
    assert [p.text.split("\n")[0] for p in posts] == ["Central bank surprises markets"]   # 2-day-old item skipped
    assert a.status["feeds"]["wire"] == "ok" and "500" in a.status["feeds"]["broken"]      # one bad feed is isolated
    assert a.poll() == [] and len(http.of(feed_url)) == 1                                  # not due yet
    now[0] += 31
    assert a.poll() == []
    assert seen_headers[-1]["If-None-Match"] == '"v1"' and "If-Modified-Since" in seen_headers[-1]
    assert "User-Agent" in seen_headers[-1]


def test_rss_adapter_backs_off_on_429():
    url = "https://busy.example/feed"
    http = Http([("GET", url, Resp(status=429, headers={"Retry-After": "600"}))])
    now = [NOW]
    a = RssAdapter(Watchlist({"rss": {"feeds": [url]}}), State(), session=http, clock=lambda: now[0])
    a.poll()
    now[0] += 300
    a.poll()
    assert len(http.calls) == 1                                  # still inside Retry-After
    now[0] += 301
    a.poll()
    assert len(http.calls) == 2


# ================================================================== webhook in
def test_webhook_field_aliases_and_context():
    p = post_from_json({"content": " hello world ", "username": "@Someone", "link": "https://example.org/p/1",
                        "image": "https://example.org/a.png", "created_at": "2026-11-25T18:00:00Z", "id": 7,
                        "quoted": {"text": "the thing quoted", "author": {"username": "orig"},
                                   "images": ["https://example.org/q.jpg"]},
                        "reply_to": "parent text"}, feed="n8n")
    assert (p.source, p.source_id, p.feed) == ("webhook", "n8n:7", "n8n")
    assert (p.author, p.text, p.url) == ("Someone", "hello world", "https://example.org/p/1")
    assert p.media_urls == ["https://example.org/a.png"] and abs(p.ts - 1795629600) < 1
    assert (p.quoted.author, p.quoted.media[0].url) == ("orig", "https://example.org/q.jpg")
    assert p.reply_to.kind == "reply" and p.reply_to.text == "parent text"


def test_webhook_shapes_limits_and_unsafe_urls():
    assert len(posts_from_body([{"text": "a"}, {"text": "b"}, {"nothing": 1}])) == 2
    assert len(posts_from_body({"posts": [{"title": "t"}]})) == 1
    assert len(posts_from_body({"text": "single"})) == 1
    with pytest.raises(ValueError):
        posts_from_body("just a string")
    with pytest.raises(ValueError):
        posts_from_body([{"text": "x"}] * 201)
    p = post_from_json({"text": "x", "url": "javascript:alert(1)",
                        "media": ["file:///etc/passwd", "data:image/png;base64,AAAA", "https://ok.example/v.mp4"]})
    assert p.url == "" and p.media_urls == ["https://ok.example/v.mp4"] and p.media[0].kind == "video"
    a, b = post_from_json({"text": "same"}), post_from_json({"text": "same"})
    assert a.id == b.id                                          # no id given: content-addressed
