"""config.py: feed settings live in launcher/config.py with every other setting (one .env, one
reader). This module only re-exports them under the names the feed code uses.
"""
from __future__ import annotations

from launcher.config import FEEDS_USER_AGENT as USER_AGENT
from launcher.config import LOOPBACK, REPO, redact
from launcher.config import FeedSettings as Settings

__all__ = ["USER_AGENT", "LOOPBACK", "REPO", "Settings", "redact"]
