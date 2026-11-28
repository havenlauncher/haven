"""server.py: the small local HTTP + SSE endpoint the web UI (or anything else on this machine) reads.

Stdlib only. Binds 127.0.0.1 by default.

    GET  /health                         which sources are on, counts, errors
    GET  /posts?limit=&source=&q=&after= recent posts, newest first
    GET  /stream[?after=<seq>]           Server-Sent Events: one `post` event per new post
    GET  /draft?id=<post id>             launch draft for a post in the feed
    POST /draft                          {"id": ...} | {"post": {...}} | {"text","url","author","images"}
    GET  /watchlist      PUT /watchlist  read / replace the watchlist
    POST /webhook[/<name>]               webhook in: JSON from your own tools becomes posts
    GET  /media/telegram/<file_id>       Telegram images, fetched with the bot token server-side

Local-only safety, since any web page you visit can aim requests at 127.0.0.1:
  * the Host header must be a loopback name (blocks DNS rebinding);
  * a request carrying an Origin header is refused unless that origin is the launcher UI;
  * writes must be Content-Type: application/json (a cross-site form cannot send that unasked);
  * binding to anything but loopback requires FEEDS_WEBHOOK_SECRET, which then guards every route.
"""
from __future__ import annotations

import hmac
import json
import queue
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .config import LOOPBACK, Settings, redact
from .draft import attach_same_post_launches, draft_from_text, launch_draft
from .hub import FeedHub
from .models import Post, canonical_key
from .watchlist import Watchlist
from .webhook import posts_from_body

MAX_BODY = 1024 * 1024
MAX_MEDIA = 10 * 1024 * 1024
KEEPALIVE_SECONDS = 15.0
_FEED_NAME = re.compile(r"^[\w.-]{1,40}$")


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class FeedServer:
    def __init__(self, hub: FeedHub, settings: Settings, watchlist: Watchlist | None = None, runner=None,
                 same_post=None):
        """`same_post` = optional radar lookup: same_post_key -> list of launch rows, or None when
        there is no radar data to answer from (see radar/samepost.py)."""
        if not settings.is_loopback() and not settings.webhook_secret:
            raise ValueError("FEEDS_HOST is not loopback: set FEEDS_WEBHOOK_SECRET before exposing the feed")
        self.hub = hub
        self.settings = settings
        self.watchlist = watchlist or hub.watchlist
        self.runner = runner
        self.same_post = same_post
        self.closing = threading.Event()
        self.httpd = ThreadingHTTPServer((settings.host, settings.port), _make_handler(self))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        """Serve on a background thread. Returns the bound port."""
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="feeds-http")
        self._thread.start()
        return self.port

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def stop(self) -> None:
        self.closing.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(3)

    # ---- route bodies (plain functions of the app, so they are easy to test and to re-mount)
    def health(self) -> dict:
        return {"ok": True, "configured": self.settings.public(),
                "sources": self.runner.status() if self.runner else {},
                "counts": dict(self.hub.counts), "last_seq": self.hub.last_seq}

    def posts(self, qs: dict) -> dict:
        def one(key: str, default: str = "") -> str:
            return (qs.get(key) or [default])[0]
        try:
            limit = max(1, min(500, int(one("limit", "50"))))
            after = int(one("after", "0"))
        except ValueError:
            raise HttpError(400, "limit and after must be integers") from None
        posts = self.hub.recent(limit=limit, source=one("source"), q=one("q"), after=after,
                                matched_only=one("matched") in ("1", "true"))
        return {"posts": [self.post_dict(p) for p in posts], "last_seq": self.hub.last_seq}

    def _same_post(self, key: str):
        """Radar rows for coins that link this post. None = no lookup, no key, or no radar data."""
        if not (self.same_post and key):
            return None
        try:
            return self.same_post(key)
        except Exception:  # noqa: BLE001  a broken radar log must not break the feed
            return None

    def post_dict(self, post: Post) -> dict:
        """The Post shape, plus `same_post_count` when radar can say how many coins link this post."""
        d = post.to_dict()
        rows = self._same_post(canonical_key(post.url))
        if rows is not None:
            d["same_post_count"] = len(rows)
        return d

    def draft(self, body: dict) -> dict:
        if body.get("id"):
            post = self.hub.get(str(body["id"]))
            if post is None:
                raise HttpError(404, "no such post in the feed (it may have aged out)")
            d = launch_draft(post)
        elif isinstance(body.get("post"), dict):
            d = launch_draft(Post.from_dict(body["post"]))
        elif body.get("text") or body.get("images"):
            images = body.get("images") if isinstance(body.get("images"), list) else []
            d = draft_from_text(str(body.get("text") or ""), url=str(body.get("url") or ""),
                                author=str(body.get("author") or ""), images=images)
        else:
            raise HttpError(400, "give id, post, or text")
        rows = self._same_post(d.get("same_post_key") or "")
        return d if rows is None else attach_same_post_launches(d, rows)

    def webhook(self, body, feed: str) -> dict:
        try:
            posts = posts_from_body(body, feed=feed)
        except ValueError as e:
            raise HttpError(400, str(e)) from None
        accepted = [p for p in posts if self.hub.publish(p)]
        return {"ok": True, "received": len(posts), "accepted": len(accepted),
                "ids": [p.id for p in accepted]}

    def media(self, kind: str, ref: str) -> tuple[bytes, str]:
        adapter = self.runner.adapter(kind) if self.runner else None
        if adapter is None:
            raise HttpError(404, f"{kind} source is not running")
        try:
            data, ctype = adapter.fetch_file(ref) if kind == "telegram" else adapter.fetch_media(ref)
        except (KeyError, ValueError):
            raise HttpError(404, "no such media") from None
        except Exception as e:  # noqa: BLE001
            raise HttpError(502, redact(str(e), self.settings.secrets())) from None
        if len(data) > MAX_MEDIA or not ctype.startswith("image/"):
            raise HttpError(415, "not an image, or too large")
        return data, ctype


def _make_handler(app: FeedServer):
    settings = app.settings

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "feeds"
        sys_version = ""

        def log_message(self, *a):   # quiet: request lines can carry ?secret=
            pass

        # ---- guards
        def _origin(self) -> str:
            return (self.headers.get("Origin") or "").rstrip("/")

        def _guard(self, write: bool, parts, qs) -> None:
            if settings.is_loopback():
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
                if host not in LOOPBACK:
                    raise HttpError(403, "bad Host header")
            origin = self._origin()
            if origin and origin not in settings.allowed_origins:
                raise HttpError(403, "origin not allowed")
            needs_secret = bool(settings.webhook_secret) and (
                not settings.is_loopback() or parts.path.startswith("/webhook"))
            if needs_secret:
                given = self.headers.get("X-Feeds-Secret") or (qs.get("secret") or [""])[0]
                if not hmac.compare_digest(given.encode(), settings.webhook_secret.encode()):
                    raise HttpError(401, "missing or wrong secret")
            if write and not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                raise HttpError(415, "Content-Type must be application/json")

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise HttpError(400, "bad Content-Length") from None
            if n > MAX_BODY:
                # Drain a bounded amount so the sender can read the 413, then drop the connection.
                self.close_connection = True
                left = min(n, 8 * MAX_BODY)
                while left > 0:
                    chunk = self.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                raise HttpError(413, "body larger than 1 MB")
            try:
                return json.loads(self.rfile.read(n).decode("utf-8") or "null")
            except (ValueError, UnicodeDecodeError):
                raise HttpError(400, "body is not valid JSON") from None

        # ---- responses
        def _cors(self) -> None:
            origin = self._origin()
            if origin and origin in settings.allowed_origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def _send(self, status: int, payload, ctype: str = "application/json") -> None:
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self._cors()
            self.end_headers()
            self.wfile.write(data)

        def _run(self, write: bool) -> None:
            parts = urlsplit(self.path)
            qs = parse_qs(parts.query)
            try:
                self._guard(write, parts, qs)
                self._route(parts.path.rstrip("/") or "/", qs)
            except HttpError as e:
                self._send(e.status, {"ok": False, "error": str(e)})
            except (BrokenPipeError, ConnectionError):
                self.close_connection = True
            except Exception as e:  # noqa: BLE001
                self._send(500, {"ok": False, "error": redact(f"{type(e).__name__}: {e}", settings.secrets())})

        def do_GET(self):     # noqa: N802
            self._run(False)

        def do_POST(self):    # noqa: N802
            self._run(True)

        do_PUT = do_POST      # noqa: N815

        def do_OPTIONS(self):  # noqa: N802  CORS preflight for the launcher UI only
            origin = self._origin()
            self.send_response(204 if origin in settings.allowed_origins else 403)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Feeds-Secret")
            self.send_header("Content-Length", "0")
            self.end_headers()

        # ---- routing
        def _route(self, path: str, qs: dict) -> None:
            m = self.command
            if m == "GET" and path in ("/", "/health"):
                return self._send(200, app.health())
            if m == "GET" and path == "/posts":
                return self._send(200, app.posts(qs))
            if m == "GET" and path == "/stream":
                return self._stream(qs)
            if m == "GET" and path == "/draft":
                return self._send(200, app.draft({"id": (qs.get("id") or [""])[0]}))
            if m == "POST" and path == "/draft":
                body = self._body()
                if not isinstance(body, dict):
                    raise HttpError(400, "body must be a JSON object")
                return self._send(200, app.draft(body))
            if m == "GET" and path == "/watchlist":
                return self._send(200, app.watchlist.data)
            if m in ("PUT", "POST") and path == "/watchlist":
                try:
                    app.watchlist.replace(self._body())
                except ValueError as e:
                    raise HttpError(400, str(e)) from None
                app.watchlist.save()
                return self._send(200, app.watchlist.data)
            if m == "POST" and (path == "/webhook" or path.startswith("/webhook/")):
                feed = path[len("/webhook/"):]
                if feed and not _FEED_NAME.match(feed):
                    raise HttpError(400, "webhook name: letters, digits, . _ - only")
                return self._send(200, app.webhook(self._body(), feed))
            if m == "GET" and path.startswith("/media/telegram/"):
                data, ctype = app.media("telegram", path[len("/media/telegram/"):])
                return self._send(200, data, ctype)
            if m == "GET" and path.startswith("/media/telegram_user/"):
                data, ctype = app.media("telegram_user", path[len("/media/telegram_user/"):])
                return self._send(200, data, ctype)
            raise HttpError(404, "not found")

        def _stream(self, qs: dict) -> None:
            # No cursor = live only. Last-Event-ID (sent by EventSource on reconnect) or ?after=<seq>
            # replays what was missed; ?after=0 replays everything still in memory.
            raw = self.headers.get("Last-Event-ID") or (qs.get("after") or [""])[0]
            try:
                after = int(raw) if raw != "" else None
            except ValueError:
                after = None
            q = app.hub.subscribe()     # subscribe first, then replay: nothing falls in the gap
            self.close_connection = True
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self._cors()
                self.end_headers()
                self.wfile.write(b"retry: 3000\n\n")
                backlog = app.hub.recent(limit=200, after=after) if after is not None else []
                sent = after or 0
                for p in reversed(backlog):
                    sent = self._event(p, sent)
                self.wfile.flush()
                while not app.closing.is_set():
                    try:
                        p = q.get(timeout=KEEPALIVE_SECONDS)
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        continue
                    sent = self._event(p, sent)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionError, OSError):
                pass
            finally:
                app.hub.unsubscribe(q)

        def _event(self, post: Post, sent: int) -> int:
            if post.seq <= sent:
                return sent
            data = json.dumps(app.post_dict(post))
            self.wfile.write(f"id: {post.seq}\nevent: post\ndata: {data}\n\n".encode("utf-8"))
            return post.seq

    return Handler
