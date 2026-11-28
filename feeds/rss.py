"""rss.py: any RSS 2.0 / RSS 1.0 / Atom feed URL the user configures.

Covers news sites, blogs, and bridges the user runs or chooses (an RSSHub instance, a
Nitter-style instance, a Truth Social bridge). This module ships no instance URLs: whether a
given bridge may be used is between the user and that bridge's operator.

Polite by default: conditional GETs (ETag / Last-Modified), a floor on the poll interval, and
Retry-After is honoured. Parsing uses the stdlib only.
"""
from __future__ import annotations

import hashlib
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

from .base import Adapter
from .config import USER_AGENT
from .hub import State
from .models import Media, Post, find_links, norm_handle, parse_ts, strip_html
from .watchlist import Watchlist

MAX_BYTES = 5 * 1024 * 1024
MIN_POLL = 30.0
_IMG_EXT = re.compile(r"\.(?:jpe?g|png|gif|webp|avif)(?:[?#]|$)", re.IGNORECASE)
_IMG_TAG = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _text(el) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def parse_feed(data, feed_url: str = "", name: str = "") -> tuple[list[Post], str]:
    """(posts, feed title) from feed XML. Raises ValueError if it is not a feed."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    if b"<!ENTITY" in data or b"<!entity" in data:
        raise ValueError("feed declares XML entities; refusing to parse it")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"not XML: {e}") from None
    if _local(root.tag) not in ("rss", "feed", "rdf"):
        raise ValueError(f"not a feed (root element <{_local(root.tag)}>)")

    feed_title = ""
    for el in root.iter():
        if _local(el.tag) in ("item", "entry"):
            break
        if _local(el.tag) == "title" and not feed_title:
            feed_title = _text(el)
    label = name or feed_title or feed_url

    posts: list[Post] = []
    for item in root.iter():
        if _local(item.tag) not in ("item", "entry"):
            continue
        first: dict[str, ET.Element] = {}
        link = ""
        media: list[Media] = []

        def add_media(url: str, kind: str = "photo") -> None:
            url = urljoin(feed_url, (url or "").strip())
            if url.startswith(("http://", "https://")) and url not in [m.url for m in media]:
                media.append(Media(url=url, kind=kind))

        def media_el(el) -> None:
            url, typ = el.get("url") or "", (el.get("type") or "").lower()
            medium = (el.get("medium") or "").lower()
            if typ.startswith("image/") or medium == "image" or _IMG_EXT.search(url):
                add_media(url)
            elif typ.startswith("video/") or medium == "video":
                add_media(url, "video")

        for el in item:                                       # direct children: the item's fields
            tag = _local(el.tag)
            if tag == "link":
                href, rel = el.get("href"), (el.get("rel") or "alternate").lower()
                if href and rel == "enclosure":
                    media_el(_Attr(url=href, type=el.get("type")))
                elif not link and (href and rel == "alternate" or not href and _text(el)):
                    link = href or _text(el)
            elif tag == "enclosure":
                media_el(el)
            elif tag not in first and not (tag == "content" and el.get("url")):
                first[tag] = el
        for el in item.iter():                                # any depth: media:group nests these
            tag = _local(el.tag)
            if tag == "thumbnail" and el.get("url"):
                add_media(el.get("url"))
            elif tag == "content" and el.get("url"):          # media:content
                media_el(el)

        title = strip_html(_text(first.get("title")))
        raw_body = ""
        for key in ("encoded", "content", "description", "summary"):
            if key in first:
                el = first[key]
                raw_body = _text(el) if len(el) == 0 else ET.tostring(el, encoding="unicode", method="html")
                if raw_body:
                    break
        for src in _IMG_TAG.findall(raw_body):
            add_media(src)
        body = strip_html(raw_body)
        if not body:
            text = title
        elif not title or re.sub(r"\W+", "", title.lower())[:60] in re.sub(r"\W+", "", body.lower()):
            text = body           # microblog bridges repeat the post as the title
        else:
            text = f"{title}\n\n{body}"

        author_el = first.get("creator")
        if author_el is None:                 # (an Element without children is falsy: no `or` here)
            author_el = first.get("author")
        author = ""
        if author_el is not None:
            name_el = next((c for c in author_el if _local(c.tag) == "name"), None)
            author = _text(name_el) if name_el is not None else _text(author_el)
            m = re.search(r"\(([^)]+)\)\s*$", author)       # RSS 2.0: "mail@example.org (Real Name)"
            author = m.group(1) if m else author
        link = urljoin(feed_url, link.strip()) if link else ""
        guid = _text(first.get("guid")) or _text(first.get("id")) or link or title
        if not guid or not (text or media):
            continue
        ts = 0.0
        for key in ("pubdate", "published", "updated", "date"):
            if key in first:
                ts = parse_ts(_text(first[key]))
                if ts:
                    break
        sid = hashlib.sha1(f"{feed_url}|{guid}".encode("utf-8")).hexdigest()[:20]
        posts.append(Post(source="rss", source_id=sid, author=(author or label).lstrip("@"),
                          author_name=feed_title, text=text, url=link, ts=ts, feed=label, media=media,
                          links=[u for u in find_links(body) if u != link]))
    return posts, feed_title


class _Attr(dict):
    """Lets an Atom <link rel="enclosure"> be handled like an RSS <enclosure> (.get on attributes)."""

    def __init__(self, **kw):
        super().__init__({k: v for k, v in kw.items() if v})


class RssAdapter(Adapter):
    name = "rss"
    interval = 5.0            # scheduler tick; each feed has its own poll_seconds

    def __init__(self, watchlist: Watchlist, state: State | None = None, session=None,
                 fresh_seconds: float = 900.0, clock=time.time):
        super().__init__()
        self.watchlist = watchlist
        self.state = state or State()
        if session is None:
            import requests
            session = requests.Session()
        self.http = session
        self.fresh_seconds = fresh_seconds
        self.clock = clock
        self._due: dict[str, float] = {}
        self.status["feeds"] = {}

    def fetch(self, feed: dict) -> list[Post]:
        """Fetch one feed and return only the items not seen before."""
        url = feed["url"]
        name = str(feed.get("name") or "")
        st = dict(self.state.get("rss", url) or {})
        headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, "
                                                       "application/xml;q=0.9, */*;q=0.5"}
        if st.get("etag"):
            headers["If-None-Match"] = st["etag"]
        if st.get("modified"):
            headers["If-Modified-Since"] = st["modified"]
        r = self.http.get(url, headers=headers, timeout=15)
        if r.status_code == 304:
            return []
        if r.status_code in (429, 503):
            retry = parse_ts((r.headers or {}).get("Retry-After")) or 300
            self._due[url] = self.clock() + min(max(retry, 60), 3600)
            raise ValueError(f"HTTP {r.status_code}, backing off")
        if r.status_code != 200:
            raise ValueError(f"HTTP {r.status_code}")
        body = r.content
        if len(body) > MAX_BYTES:
            raise ValueError("feed larger than 5 MB")
        posts, _ = parse_feed(body, feed_url=url, name=name)
        seen = list(st.get("seen") or [])
        first_run = "seen" not in st
        now = self.clock()
        fresh = []
        for p in posts:
            if p.source_id in seen:
                continue
            seen.append(p.source_id)
            if first_run and p.ts < now - self.fresh_seconds:
                continue          # do not replay a feed's whole history on first start
            if p.ts and p.ts < now - 86400:
                continue          # an old item resurfacing is not news
            fresh.append(p)
        h = r.headers or {}
        self.state.set("rss", url, {"etag": h.get("ETag") or "", "modified": h.get("Last-Modified") or "",
                                    "seen": seen[-500:]})
        return fresh

    def poll(self) -> list[Post]:
        feeds = self.watchlist.section("rss").get("feeds") or []
        now = self.clock()
        out: list[Post] = []
        touched = False
        for feed in feeds:
            url = feed["url"]
            if self._due.get(url, 0) > now:
                continue
            self._due[url] = now + max(MIN_POLL, float(feed.get("poll_seconds") or 120))
            touched = True
            label = norm_handle(feed.get("name")) or url
            try:
                out += self.fetch(feed)
                self.status["feeds"][label] = "ok"
            except Exception as e:  # noqa: BLE001  one broken feed must not stop the others
                self.status["feeds"][label] = f"{type(e).__name__}: {e}"[:160]
        if touched:
            self.state.save()
        return out
