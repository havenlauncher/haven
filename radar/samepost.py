"""samepost.py: "who else launched off this post", answered from the local radar log.

Radar rows are indexed by feeds.same_post_key(<a link the coin carries>): its X / Telegram / website
link. A row can carry links as `twitter`, `telegram`, `website`, `links` (list or dict) or inside
`metadata`. Reads the local file only: no network.

    lookup(key) -> list of launches for that post ([] = radar has link data, none match)
                -> None when the log is missing or no row in it carries a link (nothing to say)

The scanner (radar/scan.py) records each coin's metadata URI but does not fetch the metadata, so
rows it writes today have no links. Until rows carry them, lookup() is None and drafts keep
`same_post_launches: null`.
"""
from __future__ import annotations

import json
import os
import threading
import time

from feeds.models import canonical_key as same_post_key   # the function feeds.same_post_key wraps
from launcher import config

LINK_KEYS = ("twitter", "x", "telegram", "website", "url")
_lock = threading.Lock()
_cache: dict = {"path": "", "stamp": None, "checked": 0.0, "index": None}


def row_links(row: dict) -> list[str]:
    out: list[str] = []
    for holder in (row, row.get("metadata") if isinstance(row.get("metadata"), dict) else {}):
        for k in LINK_KEYS:
            if isinstance(holder.get(k), str):
                out.append(holder[k])
        links = holder.get("links")
        if isinstance(links, dict):
            out += [v for v in links.values() if isinstance(v, str)]
        elif isinstance(links, list):
            out += [v for v in links if isinstance(v, str)]
    return [u for u in out if u.strip()]


def summary(row: dict) -> dict:
    """The part of a radar row a draft shows."""
    return {"mint": row.get("mint"), "ticker": row.get("symbol"), "name": row.get("name"),
            "launch_ts": row.get("t"), "buyers": row.get("slot0_outside_wallets"),
            "peak_mc_sol": row.get("peak_mc_sol"), "flags": list(row.get("flags") or [])}


def build_index(rows) -> dict[str, list[dict]] | None:
    """same_post_key -> launches (oldest first). None if no row carries a link."""
    index: dict[str, list[dict]] = {}
    any_link = False
    for row in rows:
        if not isinstance(row, dict) or not row.get("mint"):
            continue
        keys = {same_post_key(u) for u in row_links(row)} - {""}
        any_link = any_link or bool(keys)
        for k in keys:
            if all(x["mint"] != row["mint"] for x in index.get(k, [])):
                index.setdefault(k, []).append(summary(row))
    if not any_link:
        return None
    for lst in index.values():
        lst.sort(key=lambda r: r.get("launch_ts") or 0)
    return index


def load_index(path: str | None = None) -> dict[str, list[dict]] | None:
    """Index of the radar log, re-read only when the file changes (checked at most every 2 s)."""
    path = path or config.RADAR_LOG
    with _lock:
        now = time.time()
        if _cache["path"] == path and now - _cache["checked"] < 2.0:
            return _cache["index"]
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if _cache["path"] != path or _cache["stamp"] != stamp:
            rows = []
            if stamp is not None:
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        try:
                            rows.append(json.loads(line))
                        except ValueError:
                            continue
            _cache.update(path=path, stamp=stamp, index=build_index(rows))
        _cache["checked"] = now
        return _cache["index"]


def lookup(key: str, path: str | None = None) -> list[dict] | None:
    index = load_index(path)
    if index is None or not key:
        return None
    return list(index.get(key, []))
