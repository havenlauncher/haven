"""python -m feeds <command>

    serve            run the configured sources and the local HTTP/SSE endpoint
    check            show which sources are configured (no network calls)
    draft            print a launch draft for pasted text:  draft --text "..." [--url URL]
    telegram-login   one-time interactive sign-in for the optional Telethon source
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from .config import Settings
from .draft import draft_from_text
from .runner import create
from .server import FeedServer
from .x_api import build_rules


def cmd_check(_args) -> int:
    hub, runner, watchlist, settings = create()
    print(f"data dir   {settings.data_dir}")
    print(f"watchlist  {settings.watchlist_path}")
    for name, st in runner.status().items():
        on = st.get("state") != "off"
        print(f"  {name:14} {'configured' if on else 'off':11} {st.get('detail', '')}")
    rules = build_rules(watchlist.accounts("x"), watchlist.section("x").get("keywords") or [])
    print(f"x: {len(watchlist.accounts('x'))} accounts, {len(watchlist.section('x').get('lists') or [])} lists, "
          f"{len(rules)} stream rules, cap {settings.x_daily_post_cap} posts/day, mode {settings.x_mode}")
    print(f"telegram: {len(watchlist.accounts('telegram')) or 'all'} chats;  "
          f"rss: {len(watchlist.section('rss').get('feeds') or [])} feeds")
    return 0


def cmd_serve(_args) -> int:
    hub, runner, watchlist, settings = create()
    server = FeedServer(hub, settings, watchlist, runner)
    runner.start()
    print(f"feeds on http://{settings.host}:{server.port}  (stream: /stream, webhook in: /webhook/<name>)")
    for name, st in runner.status().items():
        if st.get("state") == "off":
            print(f"  {name}: off ({st.get('detail')})")
    try:
        server.start()
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop()
        server.stop()
    return 0


def cmd_draft(args) -> int:
    print(json.dumps(draft_from_text(args.text, url=args.url, author=args.author, images=args.image),
                     indent=2, ensure_ascii=False))
    return 0


def cmd_telegram_login(_args) -> int:
    settings = Settings.from_env()
    if not (settings.telegram_api_id and settings.telegram_api_hash):
        print("set TELEGRAM_API_ID and TELEGRAM_API_HASH in .env first (see docs/FEEDS.md)")
        return 1
    try:
        import telethon  # noqa: F401
    except ImportError:
        print("pip install telethon   (see requirements-optional.txt)")
        return 1
    import os
    from .telegram_user import TelegramUserAdapter
    from .watchlist import Watchlist
    os.makedirs(settings.data_dir, exist_ok=True)
    TelegramUserAdapter(settings.telegram_api_id, settings.telegram_api_hash,
                        settings.telegram_session_path, Watchlist()).login()
    print(f"signed in. Session file: {settings.telegram_session_path}.session  (treat it like a password)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m feeds", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve").set_defaults(fn=cmd_serve)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    d = sub.add_parser("draft")
    d.add_argument("--text", required=True)
    d.add_argument("--url", default="")
    d.add_argument("--author", default="")
    d.add_argument("--image", action="append", default=[])
    d.set_defaults(fn=cmd_draft)
    sub.add_parser("telegram-login").set_defaults(fn=cmd_telegram_login)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
