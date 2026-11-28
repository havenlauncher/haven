"""runner.py: build the adapters the user has credentials for and run each on its own thread."""
from __future__ import annotations

import os
import threading

from .base import Adapter
from .config import Settings
from .hub import FeedHub, State
from .watchlist import Watchlist


def build_adapters(settings: Settings, watchlist: Watchlist, state: State) -> tuple[list[Adapter], dict]:
    """(adapters, skipped) where skipped maps a source name to why it is off."""
    adapters: list[Adapter] = []
    skipped: dict[str, str] = {}

    if settings.x_bearer_token:
        from .x_api import XAdapter
        adapters.append(XAdapter(settings.x_bearer_token, watchlist, state, mode=settings.x_mode,
                                 daily_post_cap=settings.x_daily_post_cap))
    else:
        skipped["x"] = "X_BEARER_TOKEN not set"

    if settings.telegram_bot_token:
        from .telegram_bot import TelegramBotAdapter
        adapters.append(TelegramBotAdapter(settings.telegram_bot_token, watchlist, state))
    else:
        skipped["telegram"] = "TELEGRAM_BOT_TOKEN not set"

    if settings.telegram_api_id and settings.telegram_api_hash:
        from .telegram_user import TelegramUserAdapter
        adapters.append(TelegramUserAdapter(settings.telegram_api_id, settings.telegram_api_hash,
                                            settings.telegram_session_path, watchlist))
    else:
        skipped["telegram_user"] = "TELEGRAM_API_ID / TELEGRAM_API_HASH not set (optional)"

    from .rss import RssAdapter
    adapters.append(RssAdapter(watchlist, state))
    return adapters, skipped


class FeedRunner:
    def __init__(self, hub: FeedHub, adapters: list[Adapter], skipped: dict | None = None):
        self.hub = hub
        self.adapters = adapters
        self.skipped = dict(skipped or {})
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def adapter(self, name: str) -> Adapter | None:
        return next((a for a in self.adapters if a.name == name), None)

    def start(self) -> None:
        self._stop.clear()
        for a in self.adapters:
            t = threading.Thread(target=a.run, args=(self.hub.publish, self._stop), daemon=True,
                                 name=f"feeds-{a.name}")
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)
        self._threads = []

    def status(self) -> dict:
        out = {a.name: dict(a.status) for a in self.adapters}
        out.update({name: {"state": "off", "detail": why} for name, why in self.skipped.items()})
        out["webhook"] = {"state": "ok", "detail": "POST /webhook/<name>"}
        return out


def create(settings: Settings | None = None) -> tuple[FeedHub, FeedRunner, Watchlist, Settings]:
    """Python API entry point: everything wired, nothing started.

        hub, runner, watchlist, settings = feeds.create()
        hub.on_post(lambda post: print(post.author, post.text))
        runner.start()
    """
    settings = settings or Settings.from_env()
    os.makedirs(settings.data_dir, exist_ok=True)
    watchlist = Watchlist.load(settings.watchlist_path)
    state = State(settings.state_path)
    hub = FeedHub(watchlist)
    adapters, skipped = build_adapters(settings, watchlist, state)
    return hub, FeedRunner(hub, adapters, skipped), watchlist, settings
