"""config.py: feed settings come from the environment or the repo's git-ignored .env.

Kept separate from launcher/config.py on purpose: the feeds module must work, and be testable,
without importing the launcher. TODO(integration): fold these keys into launcher.config.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER_AGENT = "byo-feeds/0.1 (local feed reader)"
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def read_dotenv(path: str) -> dict:
    """KEY=VALUE lines from a .env file. Missing file -> {}."""
    out: dict = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and v:
                    out[k] = v
    except OSError:
        pass
    return out


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    x_bearer_token: str = ""
    x_mode: str = "auto"                 # auto | stream | poll
    x_daily_post_cap: int = 500          # posts read per UTC day before the X adapter stops
    telegram_bot_token: str = ""
    telegram_api_id: str = ""
    telegram_api_hash: str = ""
    host: str = "127.0.0.1"
    port: int = 8861
    webhook_secret: str = ""
    allowed_origins: list[str] = field(default_factory=list)
    data_dir: str = ""
    watchlist_path: str = ""

    @classmethod
    def from_env(cls, env: dict | None = None, dotenv: bool = True) -> "Settings":
        """Real environment variables win over .env. Pass `env` to bypass both (tests)."""
        if env is None:
            env = dict(read_dotenv(os.path.join(REPO, ".env"))) if dotenv else {}
            env.update({k: v for k, v in os.environ.items() if v})

        def g(key: str, default: str = "") -> str:
            return str(env.get(key) or default)

        base = g("LAUNCHER_DATA_DIR", os.path.join(REPO, ".local"))
        data_dir = os.path.abspath(g("FEEDS_DATA_DIR", os.path.join(base, "feeds")))
        ui_port = _int(g("LAUNCHER_PORT"), 8860)
        origins = [o.strip().rstrip("/") for o in g("FEEDS_ALLOWED_ORIGINS").split(",") if o.strip()]
        if not origins:
            origins = [f"http://127.0.0.1:{ui_port}", f"http://localhost:{ui_port}"]
        mode = g("X_FEED_MODE", "auto").lower()
        return cls(
            x_bearer_token=g("X_BEARER_TOKEN"),
            x_mode=mode if mode in ("auto", "stream", "poll") else "auto",
            x_daily_post_cap=max(0, _int(g("X_DAILY_POST_CAP"), 500)),
            telegram_bot_token=g("TELEGRAM_BOT_TOKEN"),
            telegram_api_id=g("TELEGRAM_API_ID"),
            telegram_api_hash=g("TELEGRAM_API_HASH"),
            host=g("FEEDS_HOST", "127.0.0.1"),
            port=_int(g("FEEDS_PORT"), 8861),
            webhook_secret=g("FEEDS_WEBHOOK_SECRET"),
            allowed_origins=origins,
            data_dir=data_dir,
            watchlist_path=os.path.abspath(g("FEEDS_WATCHLIST", os.path.join(data_dir, "watchlist.json"))),
        )

    @property
    def state_path(self) -> str:
        return os.path.join(self.data_dir, "feeds_state.json")

    @property
    def telegram_session_path(self) -> str:
        return os.path.join(self.data_dir, "telegram_user")   # Telethon appends .session

    def is_loopback(self) -> bool:
        return self.host in LOOPBACK

    def public(self) -> dict:
        """What is safe to show in /health: which credentials are present, never their values."""
        return {"x": bool(self.x_bearer_token), "x_mode": self.x_mode,
                "x_daily_post_cap": self.x_daily_post_cap,
                "telegram_bot": bool(self.telegram_bot_token),
                "telegram_user": bool(self.telegram_api_id and self.telegram_api_hash),
                "webhook_secret": bool(self.webhook_secret),
                "host": self.host, "port": self.port}

    def secrets(self) -> list[str]:
        return [s for s in (self.x_bearer_token, self.telegram_bot_token, self.telegram_api_hash,
                            self.webhook_secret) if s]


def redact(text, secrets: list[str]) -> str:
    """Remove credential values from a string before it is logged, stored or returned."""
    out = str(text)
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, "***")
    return out
