"""feeds: bring your own feed.

Social posts from sources YOU authorise (your X API token, your Telegram bot, RSS/Atom URLs, a
local webhook) normalised into one Post shape, deduped, matched against a watchlist, and turned
into launch drafts. No scraping, no cookies, no other product's private feed. See docs/FEEDS.md.

Python API:

    import feeds
    hub, runner, watchlist, settings = feeds.create()      # reads .env + the watchlist file
    hub.on_post(lambda post: print(post.source, post.author, post.text))
    runner.start()
    draft = feeds.launch_draft(hub.recent(1)[0])           # a suggestion; sends nothing

Local HTTP/SSE endpoint:  python -m feeds serve   (see feeds/server.py). `python -m web` starts the
same endpoint next to the launch page when a source is configured, and shows it as the Feed panel.
Settings and name suggestions are the launcher's (launcher/config.py, launcher/suggest.py).
"""
from .config import Settings
from .draft import attach_same_post_launches, draft_from_text, launch_draft, same_post_key
from .hub import FeedHub, State
from .models import Media, Post, PostRef, canonical_key
from .runner import FeedRunner, build_adapters, create
from .server import FeedServer
from .watchlist import Watchlist

__all__ = ["Settings", "FeedHub", "State", "Media", "Post", "PostRef", "canonical_key", "FeedRunner", "FeedServer",
           "build_adapters", "create", "Watchlist", "launch_draft", "draft_from_text",
           "attach_same_post_launches", "same_post_key"]
