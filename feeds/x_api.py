"""x_api.py: X posts through the official X API v2, with the user's own Bearer token.

Two ways in, both official:
  * filtered stream  (GET /2/tweets/search/stream + rules)   push, lowest latency
  * polling          (user timelines, list timelines, recent search) with since_id

X_FEED_MODE=auto tries the stream and falls back to polling if the account's access level
refuses it. Nothing here logs in as a user, reads cookies, or calls any non-public endpoint.

Reads cost money on X's pay-per-use plan, so the adapter counts posts and stops at
X_DAILY_POST_CAP per UTC day. See docs/FEEDS.md.
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
from datetime import datetime, timezone

from .base import Adapter, AdapterError
from .config import USER_AGENT
from .hub import State
from .models import Media, Post, PostRef, parse_ts
from .watchlist import Watchlist

API = "https://api.x.com"
RULE_TAG = "byofeeds"                 # only rules carrying this tag prefix are ever added or deleted
STREAM_RULE_LEN = 1024
SEARCH_QUERY_LEN = 512
HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")

TWEET_FIELDS = "created_at,author_id,referenced_tweets,attachments,entities,note_tweet"
USER_FIELDS = "username,name"
MEDIA_FIELDS = "type,url,preview_image_url,variants"
EXPANSIONS_FULL = ("author_id,attachments.media_keys,referenced_tweets.id,"
                   "referenced_tweets.id.author_id,referenced_tweets.id.attachments.media_keys")
EXPANSIONS_BASIC = "author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id"

_REF_KIND = {"quoted": "quote", "retweeted": "repost", "replied_to": "reply"}


# ------------------------------------------------------------------ payload -> Post (pure)
def _media_from(m: dict) -> Media | None:
    kind = m.get("type")
    if kind == "photo" and m.get("url"):
        return Media(url=m["url"], kind="photo")
    if kind in ("video", "animated_gif"):
        mp4 = [v for v in m.get("variants") or [] if v.get("content_type") == "video/mp4" and v.get("url")]
        best = max(mp4, key=lambda v: v.get("bit_rate") or 0)["url"] if mp4 else ""
        preview = m.get("preview_image_url") or ""
        if best or preview:
            return Media(url=best or preview, kind="gif" if kind == "animated_gif" else "video",
                         preview_url=preview)
    return None


def _tweet_text(t: dict) -> tuple[str, list[str]]:
    """Full text with t.co links expanded and the trailing media link removed; plus external links."""
    note = t.get("note_tweet") or {}
    text = note.get("text") or t.get("text") or ""
    links: list[str] = []
    urls = ((note.get("entities") or {}).get("urls") if note.get("text") else None) \
        or (t.get("entities") or {}).get("urls") or []
    for u in urls:
        short, full = u.get("url"), u.get("expanded_url") or u.get("unwound_url")
        if not short:
            continue
        if u.get("media_key") or re.search(r"/status/\d+/(photo|video)/\d+", full or ""):
            text = text.replace(short, "")
        elif full:
            text = text.replace(short, full)
            if full not in links and not re.search(r"(?:x|twitter)\.com/[^/]+/status/\d+$", full):
                links.append(full)
    return html.unescape(text).strip(), links


def parse_payload(payload: dict, feed: str = "") -> list[Post]:
    """Posts from any v2 response: a timeline page (data = list) or a stream line (data = object)."""
    data = payload.get("data")
    if not data:
        return []
    tweets = data if isinstance(data, list) else [data]
    inc = payload.get("includes") or {}
    users = {u["id"]: u for u in inc.get("users") or [] if u.get("id")}
    media = {m["media_key"]: m for m in inc.get("media") or [] if m.get("media_key")}
    refs = {t["id"]: t for t in inc.get("tweets") or [] if t.get("id")}

    def handle(author_id) -> str:
        return (users.get(author_id) or {}).get("username") or ""

    def medias(t: dict) -> list[Media]:
        out = []
        for key in (t.get("attachments") or {}).get("media_keys") or []:
            m = _media_from(media.get(key) or {})
            if m:
                out.append(m)
        return out

    def url_for(t: dict) -> str:
        return f"https://x.com/{handle(t.get('author_id')) or 'i'}/status/{t['id']}"

    posts: list[Post] = []
    for t in tweets:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        text, links = _tweet_text(t)
        post_media = medias(t)
        quoted = reply_to = None
        for r in t.get("referenced_tweets") or []:
            kind = _REF_KIND.get(r.get("type"))
            if not kind:
                continue
            rt = refs.get(r.get("id"))
            if rt:
                rtext, _ = _tweet_text(rt)
                ref = PostRef(kind=kind, author=handle(rt.get("author_id")), text=rtext,
                              url=url_for(rt), media=medias(rt))
            else:   # the API did not expand it (deleted, protected, or not included)
                ref = PostRef(kind=kind, url=f"https://x.com/i/status/{r.get('id')}")
            if kind == "reply":
                reply_to = ref
            elif kind == "repost" or quoted is None:
                quoted = ref
        if quoted and quoted.kind == "repost":
            # A repost's own text is a truncated "RT @user: ..."; the original carries the content.
            text = quoted.text or text
            post_media = post_media or list(quoted.media)
        user = users.get(t.get("author_id")) or {}
        ts = parse_ts(t.get("created_at")) or ((int(t["id"]) >> 22) + 1288834974657) / 1000.0
        posts.append(Post(source="x", source_id=str(t["id"]), author=user.get("username") or "",
                          author_name=user.get("name") or "", text=text, url=url_for(t), ts=ts,
                          feed=feed, media=post_media, links=links, quoted=quoted, reply_to=reply_to))
    return posts


# ------------------------------------------------------------------ rules / queries (pure)
def _quote(keyword: str) -> str:
    k = keyword.strip().replace('"', "")
    return f'"{k}"' if re.search(r"[^\w$#@]", k) else k


def or_chunks(terms: list[str], max_len: int, suffix: str = "") -> list[str]:
    """Pack terms into as few `a OR b OR c` expressions as fit under max_len (suffix included)."""
    out: list[str] = []
    cur: list[str] = []

    def render(ts: list[str]) -> str:
        body = " OR ".join(ts)
        return f"({body}){suffix}" if suffix else body

    for term in terms:
        if len(render([term])) > max_len:
            continue
        if cur and len(render(cur + [term])) > max_len:
            out.append(render(cur))
            cur = []
        cur.append(term)
    if cur:
        out.append(render(cur))
    return out


def build_rules(accounts: list[str], keywords: list[str], max_len: int = STREAM_RULE_LEN) -> list[dict]:
    """Filtered-stream rules for a watchlist: `from:` rules for accounts, phrase rules for keywords."""
    rules = []
    handles = [a for a in accounts if HANDLE.match(a)]
    for i, value in enumerate(or_chunks([f"from:{a}" for a in handles], max_len)):
        rules.append({"value": value, "tag": f"{RULE_TAG}:accounts:{i}"})
    kws = [_quote(k) for k in keywords if k.strip()]
    for i, value in enumerate(or_chunks(kws, max_len, suffix=" -is:retweet")):
        rules.append({"value": value, "tag": f"{RULE_TAG}:keywords:{i}"})
    return rules


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ adapter
class XAdapter(Adapter):
    name = "x"
    interval = 5.0            # scheduler tick; each target has its own poll_seconds

    def __init__(self, bearer_token: str, watchlist: Watchlist, state: State | None = None,
                 session=None, mode: str = "auto", daily_post_cap: int = 500,
                 fresh_seconds: float = 600.0, clock=time.time):
        super().__init__(secrets=[bearer_token])
        if not bearer_token:
            raise ValueError("X_BEARER_TOKEN is not set")
        self._token = bearer_token
        self.watchlist = watchlist
        self.state = state or State()
        if session is None:
            import requests
            session = requests.Session()
        self.http = session
        self.mode = mode
        self.daily_post_cap = daily_post_cap
        self.fresh_seconds = fresh_seconds
        self.clock = clock
        self.stream_active = mode in ("auto", "stream")
        self._expansions = EXPANSIONS_FULL
        self._due: dict[str, float] = {}
        self._blocked: dict[str, float] = {}

    # ---- budget: X bills per post read, so count them
    def _budget(self) -> dict:
        day = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")
        b = self.state.get("x", "budget") or {}
        if b.get("day") != day:
            b = {"day": day, "posts": 0, "user_lookups": 0}
            self.state.set("x", "budget", b)
        return b

    def budget_left(self) -> int:
        if not self.daily_post_cap:
            return 1 << 30
        return max(0, self.daily_post_cap - self._budget()["posts"])

    def _charge(self, posts: int = 0, user_lookups: int = 0) -> None:
        b = self._budget()
        b["posts"] += posts
        b["user_lookups"] += user_lookups
        self.state.set("x", "budget", b)
        self.status["budget"] = dict(b, cap=self.daily_post_cap)

    # ---- http
    def _request(self, method: str, path: str, params: dict | None = None, body: dict | None = None,
                 stream: bool = False, timeout=20):
        now = self.clock()
        if self._blocked.get(path, 0) > now:
            raise AdapterError(f"X rate limit on {path}", status=429,
                               retry_after=self._blocked[path] - now + 1)
        try:
            r = self.http.request(method, API + path, params=params, json=body, stream=stream,
                                  timeout=timeout,
                                  headers={"Authorization": f"Bearer {self._token}",
                                           "User-Agent": USER_AGENT})
        except Exception as e:  # noqa: BLE001  network errors: retry with backoff
            raise AdapterError(f"X request failed: {type(e).__name__}") from None
        h = r.headers or {}
        reset = parse_ts(h.get("x-rate-limit-reset"))
        if r.status_code == 429 or (h.get("x-rate-limit-remaining") == "0" and reset):
            self._blocked[path] = reset or now + 60
        if r.status_code >= 400:
            raise AdapterError(f"X API {r.status_code} on {path}: {self._error_text(r)}",
                               status=r.status_code,
                               retry_after=max(5.0, (reset or now + 60) - now + 1) if r.status_code == 429 else 0,
                               fatal=r.status_code == 401)
        return r

    @staticmethod
    def _error_text(r) -> str:
        try:
            j = r.json()
        except Exception:  # noqa: BLE001
            return (getattr(r, "text", "") or "")[:200]
        errs = j.get("errors") or [{}]
        return str(j.get("detail") or j.get("title") or errs[0].get("message") or errs[0].get("detail") or j)[:200]

    def _fields(self) -> dict:
        return {"tweet.fields": TWEET_FIELDS, "user.fields": USER_FIELDS, "media.fields": MEDIA_FIELDS,
                "expansions": self._expansions}

    def _get_posts(self, path: str, params: dict, feed: str) -> tuple[list[Post], dict]:
        try:
            r = self._request("GET", path, params={**self._fields(), **params})
        except AdapterError as e:
            if e.status == 400 and self._expansions == EXPANSIONS_FULL and "expansion" in str(e).lower():
                self._expansions = EXPANSIONS_BASIC   # older access levels reject the nested media expansion
                r = self._request("GET", path, params={**self._fields(), **params})
            else:
                raise
        payload = r.json() or {}
        posts = parse_payload(payload, feed=feed)
        self._charge(posts=len(posts))
        return posts, payload.get("meta") or {}

    # ---- polling targets
    def resolve_users(self, handles: list[str]) -> dict[str, str]:
        """handle -> user id, cached in the state file (each lookup is a billed user read)."""
        cache = dict(self.state.get("x", "user_ids") or {})
        missing = [h for h in handles if h not in cache and HANDLE.match(h)]
        for i in range(0, len(missing), 100):
            batch = missing[i:i + 100]
            r = self._request("GET", "/2/users/by", params={"usernames": ",".join(batch)})
            found = {u["username"].lower(): u["id"] for u in (r.json() or {}).get("data") or []}
            self._charge(user_lookups=len(found))
            for h in batch:
                cache[h] = found.get(h, "")     # "" = X does not know this handle; do not ask again
            self.state.set("x", "user_ids", cache)
        unknown = sorted(h for h in handles if not cache.get(h))
        self.status["unknown_accounts"] = unknown
        return {h: cache[h] for h in handles if cache.get(h)}

    def _poll_cursor(self, key: str, path: str, params: dict, feed: str) -> list[Post]:
        """One since_id-driven page. The first call only looks back `fresh_seconds`."""
        since = (self.state.get("x", "since") or {}).get(key)
        if since:
            params = {**params, "since_id": since}
        else:
            params = {**params, "start_time": _iso(self.clock() - self.fresh_seconds)}
        posts, meta = self._get_posts(path, params, feed)
        newest = meta.get("newest_id") or (max((p.source_id for p in posts), key=int) if posts else None)
        if newest:
            cursors = dict(self.state.get("x", "since") or {})
            cursors[key] = newest
            self.state.set("x", "since", cursors)
        return posts

    def poll_user(self, handle: str, user_id: str, sec: dict) -> list[Post]:
        exclude = [k for k, on in (("replies", not sec.get("include_replies", False)),
                                   ("retweets", not sec.get("include_reposts", True))) if on]
        params: dict = {"max_results": 10}
        if exclude:
            params["exclude"] = ",".join(exclude)
        return self._poll_cursor(f"user:{user_id}", f"/2/users/{user_id}/tweets", params, feed=f"@{handle}")

    def poll_list(self, list_id: str) -> list[Post]:
        """List timelines have no since_id: every poll re-reads (and is billed for) the latest page."""
        posts, _ = self._get_posts(f"/2/lists/{list_id}/tweets", {"max_results": 10}, feed=f"list:{list_id}")
        seen = list(self.state.get("x", f"list_seen:{list_id}") or [])
        first = not seen
        cutoff = self.clock() - self.fresh_seconds
        fresh = [p for p in posts if p.source_id not in seen and (not first or p.ts >= cutoff)]
        self.state.set("x", f"list_seen:{list_id}", (seen + [p.source_id for p in posts if p.source_id not in seen])[-300:])
        return fresh

    def poll_search(self, query: str) -> list[Post]:
        return self._poll_cursor(f"search:{query}", "/2/tweets/search/recent",
                                 {"query": query, "max_results": 10}, feed="search")

    def poll(self) -> list[Post]:
        sec = self.watchlist.section("x")
        accounts = self.watchlist.accounts("x")
        every = max(15.0, float(sec.get("poll_seconds") or 60))
        list_every = max(30.0, float(sec.get("list_poll_seconds") or 120))
        targets: list[tuple[str, float, object]] = []
        if not self.stream_active:
            ids = self.resolve_users(accounts) if accounts else {}
            targets += [(f"user:{h}", every, (self.poll_user, h, uid, sec)) for h, uid in ids.items()]
            queries = or_chunks([_quote(k) for k in self._fetch_keywords()], SEARCH_QUERY_LEN,
                                suffix=" -is:retweet")
            targets += [(f"search:{q}", list_every, (self.poll_search, q)) for q in queries]
        targets += [(f"list:{lid}", list_every, (self.poll_list, lid)) for lid in sec.get("lists") or []]

        out: list[Post] = []
        now = self.clock()
        try:
            for key, period, call in targets:
                if self._due.get(key, 0) > now:
                    continue
                if self.budget_left() <= 0:
                    self._set("paused", f"X_DAILY_POST_CAP ({self.daily_post_cap}) reached; resumes at 00:00 UTC")
                    break
                self._due[key] = now + period
                fn, *args = call
                out += fn(*args)
            else:
                if self.status["state"] == "paused":
                    self._set("ok")
        finally:
            self.state.save()
        return out

    # ---- filtered stream
    def sync_rules(self, want: list[dict]) -> dict:
        """Make the stream's rules match `want`, touching only rules this module tagged."""
        r = self._request("GET", "/2/tweets/search/stream/rules")
        have = (r.json() or {}).get("data") or []
        want_values = {w["value"] for w in want}
        stale = [x["id"] for x in have
                 if str(x.get("tag") or "").startswith(RULE_TAG) and x.get("value") not in want_values]
        have_values = {x.get("value") for x in have if x["id"] not in stale}
        add = [w for w in want if w["value"] not in have_values]
        if stale:
            self._request("POST", "/2/tweets/search/stream/rules", body={"delete": {"ids": stale}})
        if add:
            resp = self._request("POST", "/2/tweets/search/stream/rules", body={"add": add}).json() or {}
            if resp.get("errors") and not resp.get("data"):
                raise AdapterError(f"X rejected stream rules: {self._error_text_from(resp)}", status=400)
        return {"added": len(add), "deleted": len(stale)}

    @staticmethod
    def _error_text_from(j: dict) -> str:
        e = (j.get("errors") or [{}])[0]
        return str(e.get("title") or e.get("detail") or e.get("message") or e)[:200]

    def _fetch_keywords(self) -> list[str]:
        """Keywords that are sent to X as rules / queries: only `x.keywords`. Top-level keywords
        just tag posts, so adding one can never start a billed firehose by surprise."""
        return [k for k in self.watchlist.section("x").get("keywords") or [] if k.strip()]

    def _wanted_rules(self) -> list[dict]:
        return build_rules(self.watchlist.accounts("x"), self._fetch_keywords())

    def stream_once(self, emit, stop: threading.Event) -> None:
        """Sync rules, connect, emit posts until the connection ends or the watchlist changes."""
        want = self._wanted_rules()
        version = self.watchlist.version
        if not want:
            stop.wait(5)
            return
        self.sync_rules(want)
        r = self._request("GET", "/2/tweets/search/stream", params=self._fields(), stream=True,
                          timeout=(10, 90))
        self.status["stream"] = "connected"
        try:
            for line in r.iter_lines():
                if stop.is_set() or self.watchlist.version != version or self.budget_left() <= 0:
                    break
                if not line:
                    continue    # keep-alive
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if payload.get("errors") and not payload.get("data"):
                    raise AdapterError(f"X stream error: {self._error_text_from(payload)}")
                tags = ",".join(m.get("tag") or "" for m in payload.get("matching_rules") or [])
                posts = parse_payload(payload, feed="keywords" if "keywords" in tags else "stream")
                self._charge(posts=len(posts))
                for p in posts:
                    emit(p)
                self.status["posts"] += len(posts)
                self.status["last_ok"] = time.time()
        finally:
            self.status["stream"] = "disconnected"
            close = getattr(r, "close", None)
            if close:
                close()
            self.state.save()

    def stream_loop(self, emit, stop: threading.Event) -> None:
        backoff = 20.0     # the stream endpoint allows few connects per window: reconnect slowly
        while not stop.is_set():
            wait = 2.0
            try:
                if self.budget_left() <= 0:
                    self._set("paused", f"X_DAILY_POST_CAP ({self.daily_post_cap}) reached; resumes at 00:00 UTC")
                    wait = 60.0
                else:
                    self.stream_once(emit, stop)
                    backoff = 20.0
            except AdapterError as e:
                self.status["errors"] += 1
                if e.fatal:
                    self._set("stopped", str(e))
                    self.stream_active = False
                    return
                if self.mode == "auto" and e.status in (400, 403, 404):
                    self.stream_active = False
                    self.status["stream"] = "unavailable"
                    self._set("ok", f"filtered stream refused ({e}); polling instead")
                    return
                self._set("error", str(e))
                wait = e.retry_after or backoff
                backoff = min(backoff * 2, self.max_backoff)
            except Exception as e:  # noqa: BLE001
                self.status["errors"] += 1
                self._set("error", f"stream: {type(e).__name__}")
                wait = backoff
                backoff = min(backoff * 2, self.max_backoff)
            stop.wait(wait)

    def run(self, emit, stop: threading.Event) -> None:
        if self.mode in ("auto", "stream"):
            threading.Thread(target=self.stream_loop, args=(emit, stop), daemon=True,
                             name="feeds-x-stream").start()
        super().run(emit, stop)   # lists always poll; accounts + keywords poll when the stream is off
