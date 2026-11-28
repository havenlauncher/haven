"""telegram_user.py: OPTIONAL. Channels the user's own Telegram account follows, read with Telethon.

Use this only when a bot cannot be added to a channel. It signs in as YOU, with an api_id/api_hash
you create at https://my.telegram.org, and keeps a session file in the feeds data dir. That session
file is as powerful as your logged-in phone: anyone who copies it can read and send as you.

Guard rails in this file:
  * read-only: it registers one new-message handler and never calls a send/join/edit method;
  * explicit chats only: with an empty `telegram_user.chats` watchlist it refuses to start, so it
    can never sweep up private conversations;
  * Telethon is imported lazily, so the rest of the module works without it installed.

Needs: pip install telethon  (see requirements-optional.txt), then `python -m feeds telegram-login`.
"""
from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict

from .base import Adapter
from .models import Media, Post, PostRef, find_links, parse_ts
from .watchlist import Watchlist

MEDIA_BASE = "/media/telegram_user/"
INSTALL_HINT = "Telethon is not installed: pip install telethon (see requirements-optional.txt)"


def _name(entity) -> tuple[str, str]:
    if entity is None:
        return "", ""
    title = getattr(entity, "title", None) or " ".join(
        x for x in (getattr(entity, "first_name", None), getattr(entity, "last_name", None)) if x)
    return getattr(entity, "username", None) or title or "", title or ""


def message_to_post(msg, chat=None, sender=None, media_base: str = MEDIA_BASE) -> Post | None:
    """A Post from a Telethon Message. Duck-typed (getattr only) so it is testable without Telethon."""
    text = getattr(msg, "message", None) or getattr(msg, "raw_text", None) or ""
    chat = chat if chat is not None else getattr(msg, "chat", None)
    chat_id = getattr(msg, "chat_id", None) or getattr(chat, "id", None) or 0
    chat_user, chat_title = _name(chat)
    media: list[Media] = []
    ref = f"{media_base}{chat_id}/{getattr(msg, 'id', 0)}"
    if getattr(msg, "photo", None):
        media.append(Media(url=ref, kind="photo"))
    elif getattr(msg, "video", None) or getattr(msg, "gif", None):
        media.append(Media(url=ref, kind="thumb"))
    if not text and not media:
        return None
    if getattr(msg, "post", False) or sender is None:
        author, author_name = chat_user, chat_title
    else:
        author, author_name = _name(sender)
    username = getattr(chat, "username", None)
    cid = str(chat_id)
    if username:
        url = f"https://t.me/{username}/{msg.id}"
    else:
        bare = cid[4:] if cid.startswith("-100") else cid.lstrip("-")
        url = f"https://t.me/c/{bare}/{msg.id}" if bare and bare != "0" else ""
    links = find_links(text)
    for e in getattr(msg, "entities", None) or []:
        u = getattr(e, "url", None)
        if u and u not in links:
            links.append(u)
    quoted = None
    fwd = getattr(msg, "fwd_from", None)
    if fwd is not None:
        quoted = PostRef(kind="forward", author=getattr(fwd, "from_name", None) or "")
    reply_to = None
    rep = getattr(msg, "reply_to", None)
    rid = getattr(rep, "reply_to_msg_id", None)
    if rid:
        reply_to = PostRef(kind="reply", url=url.rsplit("/", 1)[0] + f"/{rid}" if url else "")
    date = getattr(msg, "date", None)
    ts = date.timestamp() if hasattr(date, "timestamp") else parse_ts(date)
    return Post(source="telegram_user", source_id=f"{chat_id}:{msg.id}", author=author,
                author_name=author_name, text=text, url=url, ts=ts, feed=chat_user or cid,
                media=media, links=links, quoted=quoted, reply_to=reply_to)


def _chat_arg(value: str):
    v = value.strip()
    return int(v) if v.lstrip("-").isdigit() else v.lstrip("@")


class TelegramUserAdapter(Adapter):
    name = "telegram_user"

    def __init__(self, api_id: str, api_hash: str, session_path: str, watchlist: Watchlist):
        super().__init__(secrets=[api_hash])
        if not (api_id and api_hash):
            raise ValueError("TELEGRAM_API_ID / TELEGRAM_API_HASH are not set")
        self._api_id, self._api_hash = int(api_id), api_hash
        self.session_path = session_path
        self.watchlist = watchlist
        self._recent: OrderedDict[str, object] = OrderedDict()   # "chat/msg" -> Message, for media
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client = None

    def poll(self) -> list[Post]:   # push-based: run() does the work
        return []

    def _new_client(self):
        from telethon import TelegramClient   # optional dependency
        return TelegramClient(self.session_path, self._api_id, self._api_hash)

    def login(self) -> None:
        """Interactive, one time: asks for your phone number and the code Telegram sends you."""
        client = self._new_client()
        client.start()
        client.disconnect()

    def run(self, emit, stop: threading.Event) -> None:
        try:
            import telethon  # noqa: F401
        except ImportError:
            self._set("stopped", INSTALL_HINT)
            return
        while not stop.is_set():
            try:
                again = asyncio.run(self._session(emit, stop))
            except Exception as e:  # noqa: BLE001
                self.status["errors"] += 1
                self._set("error", f"{type(e).__name__}: {e}")
                again = True
            if not again:
                return
            stop.wait(15)

    async def _session(self, emit, stop: threading.Event) -> bool:
        """One connection. Returns False when retrying cannot help."""
        from telethon import events
        chats = [_chat_arg(c) for c in self.watchlist.accounts("telegram_user")]
        if not chats:
            self._set("stopped", "telegram_user.chats is empty: list the channels to read "
                                 "(this adapter never reads every chat on your account)")
            return False
        version = self.watchlist.version
        client = self._new_client()
        await client.connect()
        try:
            if not await client.is_user_authorized():
                self._set("stopped", "not signed in: run `python -m feeds telegram-login` once")
                return False
            self._client, self._loop = client, asyncio.get_running_loop()

            async def on_message(event):
                msg = event.message
                post = message_to_post(msg, await event.get_chat(), await event.get_sender())
                if post:
                    self._recent[post.source_id.replace(":", "/")] = msg
                    while len(self._recent) > 300:
                        self._recent.popitem(last=False)
                    emit(post)
                    self.status["posts"] += 1

            client.add_event_handler(on_message, events.NewMessage(chats=chats))
            self._set("ok", f"listening to {len(chats)} chats")
            while not stop.is_set() and self.watchlist.version == version and client.is_connected():
                await asyncio.sleep(0.5)
            return True
        finally:
            self._client = self._loop = None
            await client.disconnect()

    def fetch_media(self, key: str) -> tuple[bytes, str]:
        """Image bytes for a `<chat_id>/<msg_id>` media reference of a recently seen message."""
        msg = self._recent.get(key)
        if msg is None or self._client is None or self._loop is None:
            raise KeyError(key)
        thumb = None if getattr(msg, "photo", None) else -1
        fut = asyncio.run_coroutine_threadsafe(
            self._client.download_media(msg, file=bytes, thumb=thumb), self._loop)
        data = fut.result(timeout=30)
        if not data:
            raise KeyError(key)
        return data, "image/jpeg"
