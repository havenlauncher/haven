"""models.py: the one Post shape every source is normalised into, plus the keys used to dedupe.

A Post is plain data. Nothing in this file touches the network.
"""
from __future__ import annotations

import hashlib
import html
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SOURCES = ("x", "telegram", "telegram_user", "rss", "webhook")

# Hosts that show an X post under /<user>/status/<id>. Mirrors are listed only so the same post
# arriving twice (X API + an RSS bridge the user configured) collapses into one item.
_X_HOSTS = ("twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com", "xcancel.com")
_X_STATUS = re.compile(r"^/(?:[^/]+|i/web)/status(?:es)?/(\d{5,25})")
_TG_POST = re.compile(r"^/(?:s/)?(c/\d+|[A-Za-z]\w{3,})/(\d+)")
_TRACKING = ("utm_", "fbclid", "gclid", "ref_src", "ref_url", "igshid", "mc_cid", "mc_eid")


@dataclass
class Media:
    url: str
    kind: str = "photo"          # photo | video | gif | thumb | file
    preview_url: str = ""        # still image for a video/gif when the source gives one

    def to_dict(self) -> dict:
        return {"url": self.url, "kind": self.kind, "preview_url": self.preview_url}

    @property
    def image_url(self) -> str:
        """A URL that is an image: the photo itself, or the preview of a video/gif."""
        if self.kind in ("photo", "thumb"):
            return self.url
        return self.preview_url


@dataclass
class PostRef:
    """The post this one points at: what it quotes, reposts, forwards or replies to."""
    kind: str                    # quote | repost | forward | reply
    author: str = ""
    text: str = ""
    url: str = ""
    media: list[Media] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "author": self.author, "text": self.text, "url": self.url,
                "media": [m.to_dict() for m in self.media],
                "media_urls": [m.url for m in self.media if m.url]}


@dataclass
class Post:
    source: str                  # one of SOURCES
    source_id: str               # id inside that source (tweet id, chat:message, guid, ...)
    author: str = ""             # handle / channel username / feed author, without a leading @
    text: str = ""
    url: str = ""
    ts: float = 0.0              # when it was posted, unix seconds (0 = the source gave no time)
    author_name: str = ""
    feed: str = ""               # which list / chat / feed / webhook name delivered it
    media: list[Media] = field(default_factory=list)
    links: list[str] = field(default_factory=list)   # external links found in the post
    quoted: PostRef | None = None                    # quote / repost / forward
    reply_to: PostRef | None = None
    matched: list[str] = field(default_factory=list)  # watchlist hits, filled by the hub
    received_ts: float = field(default_factory=time.time)
    seq: int = 0                 # position in the hub, filled by the hub

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"

    @property
    def media_urls(self) -> list[str]:
        return [m.url for m in self.media if m.url]

    def full_text(self) -> str:
        """Post text plus the text it quotes or replies to (for keyword matching and naming)."""
        parts = [self.text]
        for ref in (self.quoted, self.reply_to):
            if ref and ref.text:
                parts.append(ref.text)
        return "\n".join(p for p in parts if p)

    def dedupe_keys(self) -> list[str]:
        keys = [self.id]
        ck = canonical_key(self.url)
        if ck:
            keys.append(ck)
        return keys

    def fingerprint(self) -> str:
        """Same author + same words = same post, even when two sources give it different ids."""
        norm = re.sub(r"https?://\S+", "", self.text.lower())
        norm = re.sub(r"[^a-z0-9]+", " ", norm).strip()[:280]
        if len(norm) < 12:
            return ""
        raw = f"{self.author.lower().lstrip('@')}|{norm}"
        return "fp:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict:
        return {"id": self.id, "seq": self.seq, "source": self.source, "source_id": self.source_id,
                "feed": self.feed, "author": self.author, "author_name": self.author_name,
                "text": self.text, "url": self.url, "ts": self.ts, "received_ts": self.received_ts,
                "media": [m.to_dict() for m in self.media], "media_urls": self.media_urls,
                "links": list(self.links),
                "quoted": self.quoted.to_dict() if self.quoted else None,
                "reply_to": self.reply_to.to_dict() if self.reply_to else None,
                "matched": list(self.matched)}

    @classmethod
    def from_dict(cls, d: dict) -> "Post":
        def media(lst) -> list[Media]:
            out = []
            for m in lst or []:
                if isinstance(m, str):
                    out.append(Media(url=m))
                elif isinstance(m, dict) and m.get("url"):
                    out.append(Media(url=str(m["url"]), kind=str(m.get("kind") or "photo"),
                                     preview_url=str(m.get("preview_url") or "")))
            return out

        def ref(r, default_kind) -> PostRef | None:
            if not isinstance(r, dict):
                return None
            return PostRef(kind=str(r.get("kind") or default_kind), author=str(r.get("author") or ""),
                           text=str(r.get("text") or ""), url=str(r.get("url") or ""),
                           media=media(r.get("media") or r.get("media_urls")))

        return cls(source=str(d.get("source") or "webhook"), source_id=str(d.get("source_id") or ""),
                   author=str(d.get("author") or ""), text=str(d.get("text") or ""),
                   url=str(d.get("url") or ""), ts=parse_ts(d.get("ts")),
                   author_name=str(d.get("author_name") or ""), feed=str(d.get("feed") or ""),
                   media=media(d.get("media") or d.get("media_urls")),
                   links=[str(u) for u in d.get("links") or []],
                   quoted=ref(d.get("quoted"), "quote"), reply_to=ref(d.get("reply_to"), "reply"),
                   matched=[str(m) for m in d.get("matched") or []])


# ---------------------------------------------------------------- helpers shared by adapters
def x_post_id(url: str) -> str | None:
    """Tweet id from an X post URL (or a known mirror of one)."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("mobile.")
    if not (host in _X_HOSTS or "nitter" in host):
        return None
    m = _X_STATUS.match(parts.path)
    return m.group(1) if m else None


def canonical_key(url: str) -> str:
    """One key per real-world post, whatever URL form it arrived as. '' if there is no URL."""
    url = (url or "").strip()
    if not url:
        return ""
    tid = x_post_id(url)
    if tid:
        return f"x:{tid}"
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower().removeprefix("www.")
    if not host:
        return ""
    if host in ("t.me", "telegram.me"):
        m = _TG_POST.match(parts.path)
        if m:
            return f"tg:{m.group(1).lower()}/{m.group(2)}"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith(_TRACKING)])
    path = parts.path.rstrip("/")
    return "url:" + urlunsplit(("https", host, path, query, ""))


def norm_handle(value) -> str:
    """'@Some_User ' -> 'some_user'. Used wherever accounts are compared."""
    return str(value or "").strip().lstrip("@").lower()


def parse_ts(value) -> float:
    """Unix seconds from whatever a source sends: a number (s or ms), ISO 8601, or RFC 822."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        return v / 1000.0 if v > 1e11 else v
    s = str(value).strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return parse_ts(float(s))
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"(?i)<\s*(br|/p|/div|/li|/h[1-6]|/blockquote)\s*/?>")
_DROP = re.compile(r"(?is)<(script|style)\b.*?</\1\s*>")


def strip_html(fragment: str) -> str:
    """Readable text from an HTML fragment. The result is only ever shown as text."""
    s = _DROP.sub(" ", fragment or "")
    s = _BLOCK.sub("\n", s)
    s = html.unescape(_TAG.sub("", s))
    s = re.sub(r"[ \t\r\f\v ]+", " ", s)
    s = re.sub(r" ?\n ?", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def find_links(text: str) -> list[str]:
    out: list[str] = []
    for u in re.findall(r"https?://[^\s<>\"')\]]+", text or ""):
        u = u.rstrip(".,;:!?")
        if u not in out:
            out.append(u)
    return out
