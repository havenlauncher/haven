"""base.py: what every source adapter has in common: a poll loop, a status line, redacted errors."""
from __future__ import annotations

import threading
import time

from .config import redact
from .models import Post


class AdapterError(Exception):
    """A source said no. `retry_after` = seconds to wait; `fatal` = do not retry (bad credentials)."""

    def __init__(self, message: str, status: int = 0, retry_after: float = 0.0, fatal: bool = False):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.fatal = fatal


class Adapter:
    name = ""
    interval = 30.0          # seconds between poll() calls
    max_backoff = 300.0

    def __init__(self, secrets: list[str] | None = None):
        self._secrets = list(secrets or [])
        self.status: dict = {"state": "idle", "detail": "", "last_ok": 0.0, "posts": 0, "errors": 0}

    # -- subclasses implement
    def poll(self) -> list[Post]:
        raise NotImplementedError

    # -- shared
    def _set(self, state: str, detail: str = "") -> None:
        self.status["state"] = state
        self.status["detail"] = redact(detail, self._secrets)[:300]

    def safe(self, text) -> str:
        return redact(text, self._secrets)

    def run(self, emit, stop: threading.Event) -> None:
        """Call poll() until `stop` is set, handing each post to `emit`. Never raises."""
        backoff = 5.0
        while not stop.is_set():
            wait = self.interval
            try:
                posts = self.poll()
                for p in posts:
                    emit(p)
                self.status["posts"] += len(posts)
                self.status["last_ok"] = time.time()
                if self.status["state"] in ("idle", "error"):
                    self._set("ok")
                backoff = 5.0
            except AdapterError as e:
                self.status["errors"] += 1
                if e.fatal:
                    self._set("stopped", str(e))
                    return
                self._set("error", str(e))
                wait = e.retry_after or backoff
                backoff = min(backoff * 2, self.max_backoff)
            except Exception as e:  # noqa: BLE001  one bad cycle must not kill the feed
                self.status["errors"] += 1
                self._set("error", f"{type(e).__name__}: {e}")
                wait = backoff
                backoff = min(backoff * 2, self.max_backoff)
            stop.wait(wait)
