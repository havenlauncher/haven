"""telegram_bot.py: Telegram posts through the official Bot API, with the user's own bot token.

The bot only receives what Telegram delivers to it: channels where it is an admin, and groups it
was added to (all messages only if privacy mode is off or it is an admin). It never sends.

The token is part of every Bot API URL, so this file never puts a URL into an error message, and
media is exposed as a local path (`/media/telegram/<file_id>`) that feeds/server.py resolves, so
the token never reaches the browser.
"""
from __future__ import annotations

import json
import mimetypes
import re
import time

from .base import Adapter, AdapterError
from .config import USER_AGENT
from .hub import State
from .models import Media, Post, PostRef, find_links, norm_handle
from .watchlist import Watchlist

API = "https://api.telegram.org"
MEDIA_BASE = "/media/telegram/"
FILE_ID = re.compile(r"^[A-Za-z0-9_-]{10,200}$")


# ------------------------------------------------------------------ update -> Post (pure)
def _chat_handle(chat: dict) -> str:
    return chat.get("username") or chat.get("title") or str(chat.get("id") or "")


def _msg_url(chat: dict, message_id) -> str:
    if not message_id:
        return ""
    if chat.get("username"):
        return f"https://t.me/{chat['username']}/{message_id}"
    cid = str(chat.get("id") or "")
    if cid.startswith("-100"):          # private channel / supergroup: link works for its members
        return f"https://t.me/c/{cid[4:]}/{message_id}"
    return ""


def _msg_media(msg: dict, base: str) -> list[Media]:
    out: list[Media] = []
    photo = msg.get("photo") or []
    if photo:
        best = max(photo, key=lambda p: (p.get("width") or 0) * (p.get("height") or 0))
        out.append(Media(url=base + best["file_id"], kind="photo"))
    for key in ("video", "animation"):
        thumb = ((msg.get(key) or {}).get("thumbnail") or (msg.get(key) or {}).get("thumb") or {}).get("file_id")
        if thumb:
            out.append(Media(url=base + thumb, kind="thumb"))
            break
    doc = msg.get("document") or {}
    if str(doc.get("mime_type") or "").startswith("image/") and doc.get("file_id") and not msg.get("animation"):
        out.append(Media(url=base + doc["file_id"], kind="photo"))
    return out


def _msg_text(msg: dict) -> tuple[str, list[str]]:
    text = msg.get("text") or msg.get("caption") or ""
    links = find_links(text)
    for e in (msg.get("entities") or []) + (msg.get("caption_entities") or []):
        if e.get("type") == "text_link" and e.get("url") and e["url"] not in links:
            links.append(e["url"])
    return text, links


def _sender(msg: dict) -> tuple[str, str]:
    chat = msg.get("chat") or {}
    if chat.get("type") == "channel":
        return chat.get("username") or chat.get("title") or "", chat.get("title") or ""
    u = msg.get("from") or msg.get("sender_chat") or {}
    name = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or u.get("title") or ""
    return u.get("username") or name, name


def _forward_ref(msg: dict) -> PostRef | None:
    o = msg.get("forward_origin")
    if o:
        kind = o.get("type")
        if kind == "channel":
            chat = o.get("chat") or {}
            return PostRef(kind="forward", author=_chat_handle(chat), url=_msg_url(chat, o.get("message_id")))
        if kind == "user":
            u = o.get("sender_user") or {}
            return PostRef(kind="forward", author=u.get("username") or u.get("first_name") or "")
        if kind == "chat":
            return PostRef(kind="forward", author=_chat_handle(o.get("sender_chat") or {}))
        return PostRef(kind="forward", author=o.get("sender_user_name") or "")
    chat = msg.get("forward_from_chat")       # Bot API < 7.0
    if chat:
        return PostRef(kind="forward", author=_chat_handle(chat),
                       url=_msg_url(chat, msg.get("forward_from_message_id")))
    if msg.get("forward_from"):
        u = msg["forward_from"]
        return PostRef(kind="forward", author=u.get("username") or u.get("first_name") or "")
    return None


def parse_update(update: dict, media_base: str = MEDIA_BASE) -> Post | None:
    """A Post from one getUpdates item, or None for anything that is not a new message."""
    msg = update.get("channel_post") or update.get("message")
    if not isinstance(msg, dict) or not msg.get("message_id"):
        return None
    chat = msg.get("chat") or {}
    text, links = _msg_text(msg)
    media = _msg_media(msg, media_base)
    if not text and not media:
        return None                    # joins, pins, stickers, polls: nothing to launch from
    author, author_name = _sender(msg)
    reply_to = None
    r = msg.get("reply_to_message")
    if isinstance(r, dict) and (r.get("text") or r.get("caption") or r.get("photo")):
        rtext, _ = _msg_text(r)
        reply_to = PostRef(kind="reply", author=_sender(r)[0], text=rtext,
                           url=_msg_url(r.get("chat") or chat, r.get("message_id")),
                           media=_msg_media(r, media_base))
    post = Post(source="telegram", source_id=f"{chat.get('id')}:{msg['message_id']}", author=author,
                author_name=author_name, text=text, url=_msg_url(chat, msg["message_id"]),
                ts=float(msg.get("date") or 0), feed=_chat_handle(chat), media=media, links=links,
                quoted=_forward_ref(msg), reply_to=reply_to)
    post._album = msg.get("media_group_id")      # type: ignore[attr-defined]  merged in merge_albums
    post._chat = chat                            # type: ignore[attr-defined]
    return post


def merge_albums(posts: list[Post]) -> list[Post]:
    """Telegram sends an album as one message per photo; fold them into the first one."""
    out: list[Post] = []
    albums: dict[str, Post] = {}
    for p in posts:
        key = getattr(p, "_album", None)
        if not key:
            out.append(p)
            continue
        key = f"{p.feed}:{key}"
        head = albums.get(key)
        if head is None:
            albums[key] = p
            out.append(p)
        else:
            head.media += p.media
            if not head.text and p.text:
                head.text, head.links = p.text, p.links
    return out


def chat_allowed(chat: dict, allowed: list[str]) -> bool:
    """`allowed` = normalised watchlist chats (usernames, ids or titles). Empty = every chat."""
    if not allowed:
        return True
    keys = {norm_handle(chat.get("username")), str(chat.get("id") or ""), norm_handle(chat.get("title"))}
    return bool(keys & set(allowed) - {""})


# ------------------------------------------------------------------ adapter
class TelegramBotAdapter(Adapter):
    name = "telegram"
    interval = 0.2            # getUpdates long-polls, so the wait happens inside the request

    def __init__(self, token: str, watchlist: Watchlist, state: State | None = None, session=None,
                 long_poll: int = 25, fresh_seconds: float = 900.0, clock=time.time):
        super().__init__(secrets=[token])
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is not set")
        self._token = token
        self.watchlist = watchlist
        self.state = state or State()
        if session is None:
            import requests
            session = requests.Session()
        self.http = session
        self.long_poll = long_poll
        self.fresh_seconds = fresh_seconds
        self.clock = clock

    def _call(self, method: str, params: dict, timeout: float = 20):
        try:
            r = self.http.get(f"{API}/bot{self._token}/{method}", params=params, timeout=timeout,
                              headers={"User-Agent": USER_AGENT})
            j = r.json()
        except Exception as e:  # noqa: BLE001  never echo the exception text: it contains the URL + token
            raise AdapterError(f"Telegram {method} failed: {type(e).__name__}") from None
        if not j.get("ok"):
            code = int(j.get("error_code") or r.status_code or 0)
            desc = self.safe(j.get("description") or "")
            if code == 409:
                desc += (" (another program is polling this bot, or the bot has a webhook set: "
                         "use a bot dedicated to this feed)")
            retry = float((j.get("parameters") or {}).get("retry_after") or 0)
            raise AdapterError(f"Telegram {method} {code}: {desc}", status=code, retry_after=retry,
                               fatal=code in (401, 404))
        return j.get("result")

    def poll(self) -> list[Post]:
        params = {"timeout": self.long_poll, "allowed_updates": json.dumps(["message", "channel_post"])}
        offset = self.state.get("telegram", "offset")
        if offset:
            params["offset"] = offset
        updates = self._call("getUpdates", params, timeout=self.long_poll + 15) or []
        allowed = self.watchlist.accounts("telegram")
        cutoff = self.clock() - self.fresh_seconds
        posts: list[Post] = []
        for u in updates:
            p = parse_update(u)
            if p and chat_allowed(getattr(p, "_chat", {}), allowed) and p.ts >= cutoff:
                posts.append(p)     # older than cutoff = backlog Telegram queued while we were off
        if updates:
            self.state.set("telegram", "offset", max(int(u.get("update_id") or 0) for u in updates) + 1)
            self.state.save()
        return merge_albums(posts)

    def fetch_file(self, file_id: str) -> tuple[bytes, str]:
        """(bytes, content type) for a file id from a post. Used by the local /media route."""
        if not FILE_ID.match(file_id or ""):
            raise ValueError("bad file id")
        info = self._call("getFile", {"file_id": file_id}) or {}
        path = info.get("file_path")
        if not path:
            raise AdapterError("Telegram getFile: no file_path")
        try:
            r = self.http.get(f"{API}/file/bot{self._token}/{path}", timeout=30,
                              headers={"User-Agent": USER_AGENT})
        except Exception as e:  # noqa: BLE001
            raise AdapterError(f"Telegram file download failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise AdapterError(f"Telegram file download {r.status_code}", status=r.status_code)
        return r.content, mimetypes.guess_type(path)[0] or "application/octet-stream"
