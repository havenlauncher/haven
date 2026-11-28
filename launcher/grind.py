"""grind.py: background pool of vanity mint keypairs ending in "pump" (what pump.fun's own site uses).

The pool lives in <data dir>/mint_pool.json (git-ignored). A mint keypair controls nothing until it
is used once to sign its own create, but it is still treated as a secret: the API only ever returns
public keys and counts. Grinding uses (cpu_count - 2) processes and takes roughly 30-60 s per mint
on a 16-thread machine. Off unless started from the UI or with `--grind N`.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import threading
import time

from . import config

POOL = config.MINT_POOL_FILE
SUFFIX = config.MINT_SUFFIX
_lock = threading.Lock()
_state = {"running": False, "target": 0, "found_this_run": 0, "started": None}


def _worker(suffix: str, q, stop) -> None:  # runs in a child process
    from solders.keypair import Keypair
    while not stop.is_set():
        for _ in range(4000):
            k = Keypair()
            if str(k.pubkey()).endswith(suffix):
                q.put(str(k))
                break


def _read() -> list[dict]:
    try:
        with open(POOL, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return []


def _write(rows: list[dict]) -> None:
    config.data_dir()
    tmp = POOL + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, POOL)


def count() -> int:
    with _lock:
        return len(_read())


def pubkeys() -> list[str]:
    with _lock:
        return [r["pubkey"] for r in _read()]


def pop():
    """Take one vanity mint Keypair from the pool (or None)."""
    from solders.keypair import Keypair
    with _lock:
        rows = _read()
        if not rows:
            return None
        r = rows.pop(0)
        _write(rows)
    return Keypair.from_base58_string(r["secret"])


def push_back(kp) -> None:
    with _lock:
        rows = _read()
        rows.insert(0, {"pubkey": str(kp.pubkey()), "secret": str(kp)})
        _write(rows)


def status() -> dict:
    return {**_state, "pool": count(), "suffix": SUFFIX}


def start(n: int) -> dict:
    if _state["running"]:
        return status()
    n = max(1, min(int(n), 20))
    _state.update(running=True, target=n, found_this_run=0, started=time.time())

    def run() -> None:
        ctx = mp.get_context("spawn")
        q, stop = ctx.Queue(), ctx.Event()
        procs = [ctx.Process(target=_worker, args=(SUFFIX, q, stop), daemon=True)
                 for _ in range(max(1, (os.cpu_count() or 4) - 2))]
        for p in procs:
            p.start()
        try:
            while _state["found_this_run"] < _state["target"] and _state["running"]:
                try:
                    secret = q.get(timeout=1)
                except Exception:  # noqa: BLE001
                    continue
                from solders.keypair import Keypair
                kp = Keypair.from_base58_string(secret)
                with _lock:
                    rows = _read()
                    rows.append({"pubkey": str(kp.pubkey()), "secret": secret})
                    _write(rows)
                _state["found_this_run"] += 1
        finally:
            stop.set()
            for p in procs:
                p.join(timeout=3)
                if p.is_alive():
                    p.terminate()
            _state["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return status()


def stop() -> dict:
    _state["running"] = False
    return status()
