"""watchlist.py: which accounts, keywords and groups to follow, per source.

The watchlist is one JSON file (see feeds/watchlist.example.json):

    {
      "keywords": ["tariff"],                          # tag posts from any source
      "mute": {"accounts": ["spam_bot"], "keywords": ["giveaway"]},
      "groups": {"politics": {"accounts": {"x": ["someone"], "telegram": ["@chan"]},
                              "keywords": ["election"]}},
      "x":             {"accounts": [], "lists": [], "keywords": [], "poll_seconds": 60},
      "telegram":      {"chats": [], "keywords": []},
      "telegram_user": {"chats": []},
      "rss":           {"feeds": [{"url": "https://example.org/feed.xml", "name": "example"}]},
      "webhook":       {"keywords": []}
    }

Accounts decide what an adapter fetches. Keywords tag a post (`matched`) so the UI can highlight
it; set "require_keyword": true in a source section to drop posts with no keyword hit.
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading

from .models import SOURCES, Post, norm_handle

_LIST_KEYS = {"accounts", "chats", "lists", "keywords"}


def validate(data) -> dict:
    """Return a cleaned copy of `data`, or raise ValueError saying what is wrong."""
    if not isinstance(data, dict):
        raise ValueError("watchlist must be a JSON object")
    out: dict = {}

    def str_list(value, where: str) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or any(not isinstance(v, (str, int)) for v in value):
            raise ValueError(f"{where} must be a list of strings")
        return [str(v).strip() for v in value if str(v).strip()]

    out["keywords"] = str_list(data.get("keywords"), "keywords")
    mute = {} if data.get("mute") is None else data["mute"]
    if not isinstance(mute, dict):
        raise ValueError("mute must be an object")
    out["mute"] = {"accounts": str_list(mute.get("accounts"), "mute.accounts"),
                   "keywords": str_list(mute.get("keywords"), "mute.keywords")}

    groups = {} if data.get("groups") is None else data["groups"]
    if not isinstance(groups, dict):
        raise ValueError("groups must be an object")
    out["groups"] = {}
    for name, g in groups.items():
        if not isinstance(g, dict):
            raise ValueError(f"groups.{name} must be an object")
        accounts = {} if g.get("accounts") is None else g["accounts"]
        if not isinstance(accounts, dict):
            raise ValueError(f"groups.{name}.accounts must be an object keyed by source")
        for src in accounts:
            if src not in SOURCES:
                raise ValueError(f"groups.{name}.accounts: unknown source {src!r}")
        out["groups"][str(name)] = {
            "accounts": {src: str_list(v, f"groups.{name}.accounts.{src}") for src, v in accounts.items()},
            "keywords": str_list(g.get("keywords"), f"groups.{name}.keywords")}

    for src in SOURCES:
        sec = {} if data.get(src) is None else data[src]
        if not isinstance(sec, dict):
            raise ValueError(f"{src} must be an object")
        clean = dict(sec)
        for key in _LIST_KEYS & set(sec):
            clean[key] = str_list(sec.get(key), f"{src}.{key}")
        if src == "rss":
            feeds = sec.get("feeds") or []
            if not isinstance(feeds, list):
                raise ValueError("rss.feeds must be a list")
            clean["feeds"] = []
            for f in feeds:
                if isinstance(f, str):
                    f = {"url": f}
                if not isinstance(f, dict) or not str(f.get("url") or "").startswith(("http://", "https://")):
                    raise ValueError("rss.feeds entries need an http(s) url")
                clean["feeds"].append(dict(f, url=str(f["url"]).strip()))
        out[src] = clean
    unknown = set(data) - set(out)
    if unknown:
        raise ValueError(f"unknown watchlist keys: {', '.join(sorted(unknown))}")
    return out


def _kw_pattern(keyword: str) -> re.Pattern:
    # Whole-word match that also works for $TICKER, #tag and multi-word phrases.
    return re.compile(r"(?<!\w)" + re.escape(keyword.strip()) + r"(?!\w)", re.IGNORECASE)


class Watchlist:
    """Thread-safe holder. Adapters read it every cycle, so an edit applies without a restart."""

    def __init__(self, data: dict | None = None, path: str = ""):
        self._lock = threading.RLock()
        self.path = path
        self.version = 0
        self._data: dict = {}
        self._patterns: dict[str, re.Pattern] = {}
        self.replace(data or {})

    # ---- load / save
    @classmethod
    def load(cls, path: str) -> "Watchlist":
        data: dict = {}
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        return cls(data, path=path)

    def save(self) -> None:
        if not self.path:
            return
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def replace(self, data: dict) -> None:
        clean = validate(data)
        with self._lock:
            self._data = clean
            self._patterns = {}
            self.version += 1

    @property
    def data(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    # ---- read
    def section(self, source: str) -> dict:
        with self._lock:
            return copy.deepcopy(self._data.get(source) or {})

    def accounts(self, source: str) -> list[str]:
        """Accounts (or chats) to follow on a source: its own list plus every group's."""
        with self._lock:
            sec = self._data.get(source) or {}
            raw = list(sec.get("accounts") or []) + list(sec.get("chats") or [])
            for g in self._data["groups"].values():
                raw += g["accounts"].get(source) or []
        out: list[str] = []
        for a in raw:
            h = norm_handle(a)
            if h and h not in out:
                out.append(h)
        return out

    def keywords(self, source: str) -> list[str]:
        with self._lock:
            raw = list(self._data["keywords"]) + list((self._data.get(source) or {}).get("keywords") or [])
        out: list[str] = []
        for k in raw:
            if k.lower() not in [o.lower() for o in out]:
                out.append(k)
        return out

    def _hit(self, keyword: str, text: str) -> bool:
        pat = self._patterns.get(keyword)
        if pat is None:
            pat = self._patterns[keyword] = _kw_pattern(keyword)
        return bool(pat.search(text))

    # ---- match
    def apply(self, post: Post) -> tuple[bool, list[str]]:
        """(keep?, matched labels) for a post. Labels: account:<h>, keyword:<k>, group:<g>."""
        with self._lock:
            d = self._data
            author = norm_handle(post.author)
            feed = norm_handle(post.feed)
            text = post.full_text()
            if author and author in {norm_handle(a) for a in d["mute"]["accounts"]}:
                return False, []
            if any(self._hit(k, text) for k in d["mute"]["keywords"]):
                return False, []
            matched: list[str] = []
            watched = set(self.accounts(post.source))
            for who in (author, feed):
                if who and who in watched and f"account:{who}" not in matched:
                    matched.append(f"account:{who}")
            kw_hit = False
            for k in self.keywords(post.source):
                if self._hit(k, text):
                    kw_hit = True
                    matched.append(f"keyword:{k.lower()}")
            for name, g in d["groups"].items():
                members = {norm_handle(a) for a in g["accounts"].get(post.source) or []}
                group_kw = any(self._hit(k, text) for k in g["keywords"])
                if (author and author in members) or (feed and feed in members) or group_kw:
                    matched.append(f"group:{name}")
                    kw_hit = kw_hit or group_kw
            if (d.get(post.source) or {}).get("require_keyword") and not kw_hit:
                return False, matched
            return True, matched
