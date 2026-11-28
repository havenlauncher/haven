"""webhook.py: turn whatever JSON another tool POSTs at us into Posts.

There is no fixed schema to learn. Send an object, a list of objects, or {"posts": [...]}, using
any of the common field names below (first one present wins):

    text    : text | content | body | message | description | title
    author  : author | username | user | handle | screen_name | from | channel
    url     : url | link | permalink | post_url
    media   : media | media_urls | images | image | image_url | photo   (a URL or a list of them)
    ts      : ts | timestamp | created_at | date | time | published     (unix s/ms, ISO 8601 or RFC 822)
    id      : id | source_id | guid
    quoted / reply_to : an object with the same text/author/url/media fields

Works with n8n, Make, Zapier, IFTTT "Make a web request", or a five-line script of your own.
"""
from __future__ import annotations

import hashlib
import re

from .models import Media, Post, PostRef, find_links, parse_ts

_TEXT = ("text", "content", "body", "message", "description", "title")
_AUTHOR = ("author", "username", "user", "handle", "screen_name", "from", "channel")
_URL = ("url", "link", "permalink", "post_url")
_MEDIA = ("media", "media_urls", "images", "image", "image_url", "photo")
_TS = ("ts", "timestamp", "created_at", "date", "time", "published")
_ID = ("id", "source_id", "guid")
_VIDEO_EXT = re.compile(r"\.(?:mp4|mov|webm|m3u8)(?:[?#]|$)", re.IGNORECASE)
MAX_TEXT = 10000


def _pick(d: dict, keys) -> object:
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _name(value) -> str:
    if isinstance(value, dict):       # e.g. {"username": "...", "name": "..."}
        value = _pick(value, ("username", "screen_name", "handle", "name", "id"))
    return str(value or "").strip().lstrip("@")


def _media(value) -> list[Media]:
    items = value if isinstance(value, list) else [value]
    out: list[Media] = []
    for it in items:
        preview = ""
        kind = ""
        if isinstance(it, dict):
            kind = str(it.get("kind") or it.get("type") or "")
            preview = str(it.get("preview_url") or it.get("thumbnail") or "")
            it = it.get("url") or it.get("src")
        url = str(it or "").strip()
        if not url.startswith(("http://", "https://")) or url in [m.url for m in out]:
            continue                 # http(s) only: no file:, data: or javascript: URLs
        if kind not in ("photo", "video", "gif", "thumb", "file"):
            kind = "video" if _VIDEO_EXT.search(url) else "photo"
        out.append(Media(url=url, kind=kind, preview_url=preview if preview.startswith("http") else ""))
    return out


def _ref(value, kind: str) -> PostRef | None:
    if isinstance(value, str) and value.strip():
        return PostRef(kind=kind, text=value.strip()[:MAX_TEXT])
    if not isinstance(value, dict):
        return None
    url = str(_pick(value, _URL) or "")
    return PostRef(kind=str(value.get("kind") or kind), author=_name(_pick(value, _AUTHOR)),
                   text=str(_pick(value, _TEXT) or "")[:MAX_TEXT],
                   url=url if url.startswith(("http://", "https://")) else "",
                   media=_media(_pick(value, _MEDIA)))


def post_from_json(item: dict, feed: str = "") -> Post | None:
    """One Post from one JSON object, or None if it carries neither text nor media."""
    if not isinstance(item, dict):
        return None
    text = str(_pick(item, _TEXT) or "").strip()[:MAX_TEXT]
    media = _media(_pick(item, _MEDIA))
    if not text and not media:
        return None
    url = str(_pick(item, _URL) or "").strip()
    if not url.startswith(("http://", "https://")):
        url = ""
    author = _name(_pick(item, _AUTHOR))
    ts = parse_ts(_pick(item, _TS))
    sid = str(_pick(item, _ID) or "").strip()
    if not sid:                      # no id given: same content = same post
        sid = hashlib.sha1(f"{feed}|{author}|{url}|{text}".encode("utf-8")).hexdigest()[:20]
    feed = feed or str(item.get("feed") or "")
    return Post(source="webhook", source_id=f"{feed}:{sid}" if feed else sid, author=author,
                author_name=str(item.get("author_name") or item.get("name") or ""), text=text, url=url,
                ts=ts, feed=feed, media=media, links=[u for u in find_links(text) if u != url],
                quoted=_ref(_pick(item, ("quoted", "quote", "repost_of")), "quote"),
                reply_to=_ref(_pick(item, ("reply_to", "in_reply_to", "parent")), "reply"))


def posts_from_body(body, feed: str = "") -> list[Post]:
    """Posts from a decoded JSON body: an object, a list, or {"posts": [...]} / {"items": [...]}."""
    if isinstance(body, dict):
        inner = body.get("posts") if isinstance(body.get("posts"), list) else body.get("items")
        items = inner if isinstance(inner, list) else [body]
    elif isinstance(body, list):
        items = body
    else:
        raise ValueError("body must be a JSON object or array")
    if len(items) > 200:
        raise ValueError("at most 200 posts per request")
    return [p for p in (post_from_json(i, feed) for i in items) if p]
