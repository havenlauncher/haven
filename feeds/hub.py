"""hub.py: where every adapter publishes. Dedupes, tags against the watchlist, keeps the recent
posts in memory and fans new ones out to subscribers (the SSE endpoint, or your own callback).

Also holds State: the small JSON file adapters use to remember cursors between runs.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from collections import OrderedDict, deque

from .models import Post
from .watchlist import Watchlist


class State:
    """Namespaced key/value store persisted as one JSON file. Holds cursors, never credentials."""

    def __init__(self, path: str = ""):
        self.path = path
        self._lock = threading.RLock()
        self._data: dict = {}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self._data = loaded
            except (OSError, ValueError):
                self._data = {}   # a corrupt cursor file only costs a re-read; start clean

    def get(self, ns: str, key: str, default=None):
        with self._lock:
            return self._data.get(ns, {}).get(key, default)

    def set(self, ns: str, key: str, value) -> None:
        with self._lock:
            self._data.setdefault(ns, {})[key] = value

    def save(self) -> None:
        if not self.path:
            return
        with self._lock:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f)
            os.replace(tmp, self.path)


class FeedHub:
    def __init__(self, watchlist: Watchlist | None = None, max_posts: int = 2000,
                 max_keys: int = 20000, fingerprint_window: float = 900.0):
        self.watchlist = watchlist or Watchlist()
        self._lock = threading.RLock()
        self._posts: deque[Post] = deque(maxlen=max_posts)
        self._by_id: dict[str, Post] = {}
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._max_keys = max_keys
        self._fp_window = fingerprint_window
        self._subs: list[queue.Queue] = []
        self._callbacks: list = []
        self._seq = 0
        self.counts = {"published": 0, "duplicate": 0, "filtered": 0}

    # ---- publish
    def publish(self, post: Post) -> bool:
        """Add a post. False if it is a duplicate or the watchlist dropped it."""
        now = time.time()
        with self._lock:
            keys = post.dedupe_keys()
            if any(k in self._seen for k in keys):
                self.counts["duplicate"] += 1
                return False
            fp = post.fingerprint()
            if fp and now - self._seen.get(fp, -1e18) < self._fp_window:
                self.counts["duplicate"] += 1
                for k in keys:
                    self._remember(k, now)
                return False
            for k in keys:
                self._remember(k, now)
            if fp:
                self._remember(fp, now)
            keep, matched = self.watchlist.apply(post)
            if not keep:
                self.counts["filtered"] += 1
                return False
            post.matched = matched
            self._seq += 1
            post.seq = self._seq
            if len(self._posts) == self._posts.maxlen:
                self._by_id.pop(self._posts[0].id, None)
            self._posts.append(post)
            self._by_id[post.id] = post
            self.counts["published"] += 1
            subs = list(self._subs)
            callbacks = list(self._callbacks)
        for q in subs:
            try:
                q.put_nowait(post)
            except queue.Full:
                pass   # a slow reader misses live items; it can catch up from /posts?after=
        for cb in callbacks:
            try:
                cb(post)
            except Exception:  # noqa: BLE001  a bad callback must not stop the feed
                pass
        return True

    def publish_many(self, posts) -> int:
        return sum(1 for p in posts if self.publish(p))

    def _remember(self, key: str, now: float) -> None:
        self._seen[key] = now
        self._seen.move_to_end(key)
        while len(self._seen) > self._max_keys:
            self._seen.popitem(last=False)

    # ---- read
    def get(self, post_id: str) -> Post | None:
        with self._lock:
            return self._by_id.get(post_id)

    def recent(self, limit: int = 50, source: str = "", q: str = "", after: int = 0,
               matched_only: bool = False) -> list[Post]:
        """Newest first. `after` = only posts with seq greater than this."""
        ql = q.lower().strip()
        out: list[Post] = []
        with self._lock:
            for p in reversed(self._posts):
                if p.seq <= after:
                    break
                if source and p.source != source:
                    continue
                if matched_only and not p.matched:
                    continue
                if ql and ql not in p.full_text().lower() and ql not in p.author.lower():
                    continue
                out.append(p)
                if len(out) >= limit:
                    break
        return out

    @property
    def last_seq(self) -> int:
        return self._seq

    # ---- subscribe
    def subscribe(self, maxsize: int = 500) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def on_post(self, callback) -> None:
        """Python API: call `callback(post)` for every new post (runs on the adapter's thread)."""
        with self._lock:
            self._callbacks.append(callback)
