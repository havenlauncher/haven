# Feeds: bring your own feed

`feeds/` gives the launcher a live social feed and a "launch from post" helper, using only sources
**you** authorise: your own X API token, your own Telegram bot (or, optionally, your own Telegram
account), any RSS/Atom URL, and a local webhook your other tools can post to.

Every source is turned into the same `Post` shape, deduplicated, matched against your watchlist,
and offered to the UI over a small local HTTP + SSE endpoint. A post can be turned into a launch
**draft** (name and ticker ideas, the post's own images, links). A draft never sends anything.

Status: wired into the launch page. `python -m web` starts the feed next to the page when a
source is configured and shows it as the **Feed** panel; see [In the launch page](#in-the-launch-page).
`python -m feeds serve` still runs it on its own.

| Source | What you need | Cost | Latency |
|---|---|---|---|
| X (official API v2) | Bearer token from your own X developer app | Paid per post read (see below) | Stream: push. Polling: your `poll_seconds` |
| Telegram bot | Bot token from @BotFather, bot added to the chats | Free | Push (long polling) |
| Telegram user account (optional) | `api_id` / `api_hash` from my.telegram.org + Telethon | Free | Push |
| RSS / Atom | A feed URL | Free | Your `poll_seconds` (floor 30 s) |
| Webhook in | Anything that can POST JSON to localhost | Free | Instant |

## Quick start

```
python -m feeds check      # what is configured; makes no network calls
python -m web              # the launch page with the Feed panel (http://127.0.0.1:8860)
python -m feeds serve      # or: only the sources + http://127.0.0.1:8861, no page
python -m feeds draft --text "They named it \"Moon Dog\"" --url https://x.com/someone/status/123
```

1. Copy the feed keys you need from `.env.example` (the "Feeds" block) into the repo's `.env`
   (git-ignored).
2. Copy `feeds/watchlist.example.json` to `.local/feeds/watchlist.json` and edit it, or use the
   watchlist editor in the Feed panel (`PUT /watchlist`).
3. `python -m web`.

A source with no credentials is simply off. RSS and the webhook need none.

## In the launch page

`python -m web` starts the feed hub, its sources and the local endpoint below **only if a source
is configured**: an X or Telegram credential in `.env`, an RSS feed in the watchlist, or
`FEEDS_WEBHOOK_SECRET`. Otherwise no second port is opened and the panel shows an "Add a source"
note with a button that starts the endpoint anyway (webhook in, plus the watchlist editor, which
is where an RSS feed is added). `python -m web --no-feeds` never starts it at launch.

The Feed panel:

- **Live list**: backfilled from `GET /posts`, then `EventSource` on `/stream?after=<last seq>`.
  Each card shows the source, author, age, text, the quoted or replied-to post, image thumbnails
  and the watchlist hits (`matched`). "watchlist hits only" filters the list.
- **Source status** from `GET /health` every 10 s: one chip per source (state, post count, stream
  state, errors; a broken RSS feed is named), and the **X daily budget**: posts read today against
  `X_DAILY_POST_CAP`.
- **Watchlist editor**: the JSON from `GET /watchlist`, saved with `PUT /watchlist` (validated;
  applies without a restart), plus a one-line "add" for an account, keyword, chat, RSS URL or mute.
- **Launch from post**: `GET /draft?id=<post id>`, then the draft's `form` (name, ticker,
  description, links) is put into the variant you chose (A, B or C). The draft's other name
  options appear as the usual suggestions, and the post's images appear under the rights warning
  with **none selected**: the variant's image stays empty until you click one or upload your own.
  From there it is the same path as a hand-filled form: upload the metadata, **Simulate**, then
  type LAUNCH. A draft cannot skip any of it.
- If the radar log can answer it, a card shows how many coins already launched off the same post,
  and the draft lists them (see `same_post_launches` below).

The page reads the endpoint from its own origin (`http://127.0.0.1:<LAUNCHER_PORT>`), which is
the endpoint's default allowed origin. Nothing in the panel can send a transaction.

## X / Twitter

Uses only the documented X API v2 with an app-only Bearer token:

- **Filtered stream** (`GET /2/tweets/search/stream` + rules): X pushes matching posts to you.
- **Polling**: user timelines (`GET /2/users/:id/tweets`), list timelines
  (`GET /2/lists/:id/tweets`) and recent search (`GET /2/tweets/search/recent`) with `since_id`.

Setup:

1. Create a project and app in the X developer console (https://developer.x.com) and add billing
   if your plan needs it.
2. Copy the app's **Bearer Token** into `.env` as `X_BEARER_TOKEN=`. Nothing else is needed:
   the module never posts, so it needs no user login and no write permission.
3. Put handles in the watchlist under `x.accounts` (and/or `groups.<name>.accounts.x`), list ids
   under `x.lists`, phrases to search all of X for under `x.keywords`.

`X_FEED_MODE`:

- `auto` (default): try the filtered stream; if X answers 400/403/404 for your access level, fall
  back to polling and say so in `/health`.
- `stream`: stream only for accounts and keywords (keeps retrying on errors).
- `poll`: never open the stream.

Lists are always polled (the stream has no rule for them here).

Stream rules are built from the watchlist: accounts become `from:a OR from:b ...` rules packed up
to the rule length limit, keywords become `(kw1 OR "two words") -is:retweet`. The module tags its
rules `byofeeds:*` and only ever adds or deletes rules with that tag, so rules you created for
something else on the same app are left alone.

### What X charges

Numbers below are from https://docs.x.com/x-api/getting-started/pricing as read on 2026-11-25.
**Check current pricing before you rely on them**; X has changed its plans several times.

- Pricing is **pay-per-usage**: no subscription, you buy credits and pay per resource returned.
- Post read: **$0.005** per post. User read: **$0.010** per user. "Owned reads" (your own
  account's data): $0.001.
- Pay-per-usage is capped at 3 million post reads per billing cycle; above that is Enterprise
  (price on request).
- The pricing page no longer lists the older Free / Basic / Pro subscriptions. If your account is
  still on one of those, your limits are whatever your developer console shows.

What that means here:

- Every post the stream delivers or a poll returns is a billed read. A poll that returns nothing
  new costs nothing in post reads, which is why polling uses `since_id`.
- Handle to user-id lookups are billed user reads, so they are done once and cached in
  `.local/feeds/feeds_state.json`.
- **List timelines have no `since_id`**: each poll re-reads the latest page (10 posts). Keep
  `x.list_poll_seconds` high (default 120) or avoid lists.
- Keyword rules can match a lot of posts. Start narrow.
- Posts that X expands for context (the quoted or replied-to post) may also be billed; the
  module's counter does not include them. Treat the cap as a guard, not an invoice.

**Spend guard:** `X_DAILY_POST_CAP` (default `500`, about $2.50/day at $0.005) stops all X reads
for the rest of the UTC day once that many posts have been read. `0` removes the cap. You can
also set a hard spending limit in the X developer console; do both.

### X rate limits

From https://docs.x.com/x-api/fundamentals/rate-limits (app-only auth, per 15 minutes), read
2026-11-25. Check the page for your plan.

| Endpoint | Per app / 15 min | Notes |
|---|---|---|
| `GET /2/users/:id/tweets` | 10,000 | |
| `GET /2/lists/:id/tweets` | 900 | |
| `GET /2/tweets/search/recent` | 450 | query up to 512 chars |
| `GET /2/users/by` | 300 | up to 100 handles per call |
| `GET /2/tweets/search/stream` | 50 connects | 1 connection, 1,000 rules, 1,024 chars per rule on pay-per-use |
| `POST /2/tweets/search/stream/rules` | 100 | |

The adapter reads `x-rate-limit-remaining` / `x-rate-limit-reset` on every response, stops
calling an endpoint until its reset time after a 429, and reconnects the stream with a backoff
that starts at 20 s. With the default 60 s poll interval the rate limits are not the constraint;
cost is.

One stream connection is allowed per app on pay-per-use. If something else already uses your
app's stream, give this module its own app or use `X_FEED_MODE=poll`.

## Telegram: bot (recommended)

Uses the official Bot API (`getUpdates` long polling). Free.

1. Talk to **@BotFather**, `/newbot`, copy the token into `.env` as `TELEGRAM_BOT_TOKEN=`.
   Use a bot dedicated to this feed.
2. Add the bot where you want to read:
   - **Channel**: add it as an administrator (no permissions beyond the default are needed).
     Telegram only delivers channel posts to admin bots.
   - **Group**: add it as a member, then either make it an admin or turn off privacy mode
     (@BotFather, `/setprivacy`, Disable). With privacy mode on, a bot only sees commands and
     replies to itself.
3. Optionally list chats under `telegram.chats` (`@username`, numeric id, or exact title). Empty
   means every chat the bot is in.

Limits and behaviour:

- You can only read chats where you can add your bot. For a channel you do not run, ask its
  admins, or use an RSS bridge, or the optional user-account source below.
- One consumer per bot: if another program polls the same token, or the bot has a webhook set,
  Telegram answers 409 and `/health` says so.
- Telegram keeps undelivered updates for about 24 hours. On start the module drops anything
  older than 15 minutes instead of replaying it as if it were live.
- Photos are exposed as `/media/telegram/<file_id>` on the local endpoint, which downloads them
  with your token server-side. The token is part of every Bot API URL, so it is never put in a
  post, a log line, an error message or anything the browser sees. Bots can download files up to
  20 MB.
- Albums (several photos in one post) are merged into one `Post`.

## Telegram: your own account (optional, read this first)

`feeds/telegram_user.py` reads channels **your Telegram account** follows, through Telethon and
Telegram's own client API (MTProto). Use it only when you cannot add a bot.

What you are agreeing to:

- It signs in **as you**. The session file (`.local/feeds/telegram_user.session`) is as powerful
  as your logged-in phone: anyone who copies it can read your messages and send as you. It lives
  in the git-ignored data dir; do not sync, share or commit it. To revoke it, open Telegram,
  Settings, Devices, and terminate the session.
- `api_id` / `api_hash` are issued to you personally and fall under Telegram's API Terms of
  Service (https://core.telegram.org/api/terms). Automating an account against those terms can
  get it limited or banned. This module only listens; it never sends, joins, reacts or edits.
- It refuses to start unless `telegram_user.chats` lists the channels to read. It will not sweep
  every chat on your account, so private conversations are never ingested.

Setup:

1. `pip install telethon` (listed in `requirements-optional.txt`).
2. Create an app at https://my.telegram.org (API development tools) and put `TELEGRAM_API_ID=`
   and `TELEGRAM_API_HASH=` in `.env`.
3. `python -m feeds telegram-login` once; enter your phone number and the code Telegram sends.
4. List channels under `telegram_user.chats` and run `python -m feeds serve`.

Cost: free. Telegram enforces its own flood limits; a listener like this stays far below them.
This adapter is covered by offline tests of the message conversion only; it has not been run
against a live account.

## RSS / Atom

Any feed URL: news sites, blogs, release feeds, or a bridge you choose to run or use (an RSSHub
instance, a Nitter-style instance, a Truth Social bridge). This repo ships no instance URLs.
Whether a public bridge permits your use is between you and its operator, and bridges that work
by scraping can break or disappear at any time; self-hosting one is your decision and your
responsibility.

```json
"rss": {"feeds": [{"url": "https://example.org/feed.xml", "name": "example", "poll_seconds": 120}]}
```

- Cost: free.
- Polling: default every 120 s per feed, never faster than 30 s. Requests are conditional
  (`If-None-Match` / `If-Modified-Since`), so an unchanged feed costs the server almost nothing.
  `429` / `503` and `Retry-After` are honoured (back off 1 to 60 minutes).
- On first start only items from the last 15 minutes are emitted; a feed's history is not
  replayed.
- A post from an X bridge and the same post from the X API collapse into one item (see Dedupe).
- Parsing is stdlib only. Feeds that declare XML entities, or are larger than 5 MB, are refused.

## Webhook in

`POST http://127.0.0.1:8861/webhook/<name>` with `Content-Type: application/json`. `<name>` is a
label of your choice (it becomes the post's `feed`). Send one object, a list, or
`{"posts": [...]}`. Common field names are understood (first present wins):

| Field | Accepted names |
|---|---|
| text | `text`, `content`, `body`, `message`, `description`, `title` |
| author | `author`, `username`, `user`, `handle`, `screen_name`, `from`, `channel` |
| url | `url`, `link`, `permalink`, `post_url` |
| media | `media`, `media_urls`, `images`, `image`, `image_url`, `photo` (URL or list) |
| time | `ts`, `timestamp`, `created_at`, `date`, `time`, `published` |
| id | `id`, `source_id`, `guid` |
| context | `quoted`, `reply_to` (objects with the same fields) |

```
curl -X POST http://127.0.0.1:8861/webhook/myscript -H "Content-Type: application/json" \
  -d '{"text": "something happened", "author": "someone", "url": "https://example.org/p/1", "image": "https://example.org/a.jpg"}'
```

- **n8n / scripts on the same machine**: point an HTTP Request node at the URL above.
- **IFTTT, Zapier, Make and other cloud tools** cannot reach `127.0.0.1`. You need a tunnel you
  control to the feeds port; if you do that, set `FEEDS_WEBHOOK_SECRET` and send it as the
  `X-Feeds-Secret` header (or `?secret=` when the tool cannot set headers). A tunnel makes the
  endpoint reachable from the internet: the secret is what stands in front of it.
- Limits: 1 MB per request, 200 posts per request, http(s) URLs only.

Do not use the webhook to pipe in another product's private feed. See the next section.

## Why this module does not scrape

"Bring your own feed" means the data arrives through a door its owner opened for you: an API you
hold credentials for, a feed URL meant to be read by programs, or data you push in yourself.
The module deliberately contains **no**:

- X session cookies, `auth_token` reuse, guest tokens, or calls to X's internal web/GraphQL APIs;
- headless browsers or browser extensions that read a logged-in tab;
- endpoints, keys or decryption taken from other trackers' or terminals' private feeds.

Reasons, in order of how much they should matter to you:

1. **It is not ours to take.** X's Terms of Service prohibit crawling or scraping the service
   without X's written consent; paid trackers' feeds are their product, built on data they pay
   for. Read the terms of anything you connect.
2. **Your account is the collateral.** Cookie and session scraping needs your real login. The
   realistic outcomes are a locked or suspended account, and a tool holding a credential that
   can post, DM and change settings as you. An app-only Bearer token can do none of that, and a
   bot token can only act as the bot.
3. **It rots.** Private endpoints change without notice; a feed you launch from should not die
   on a Tuesday because a query id rotated.
4. **Open source spreads.** Whatever ships here gets run by strangers with their own accounts.
   We will not hand them something that gets those accounts banned.

The honest trade-off: paid trackers run large account lists at low latency and absorb the data
cost. With your own X token you pay per post, so a focused watchlist (tens of accounts, a few
keywords) is the realistic shape. Telegram, RSS and the webhook cost nothing.

## Watchlist

One JSON file, default `.local/feeds/watchlist.json` (`FEEDS_WATCHLIST` to move it). Template:
`feeds/watchlist.example.json`. Edits through `PUT /watchlist` are validated, saved, and apply
without a restart (the X stream reconnects with new rules).

```json
{
  "keywords": ["tariff"],
  "mute": {"accounts": ["spam_account"], "keywords": ["giveaway"]},
  "groups": {
    "news": {"accounts": {"x": ["example_news"], "telegram": ["@example_channel"]}, "keywords": ["breaking"]}
  },
  "x": {"accounts": ["example_account"], "lists": [], "keywords": [], "poll_seconds": 60,
        "list_poll_seconds": 120, "include_replies": false, "include_reposts": true},
  "telegram": {"chats": []},
  "telegram_user": {"chats": []},
  "rss": {"feeds": [{"url": "https://example.org/feed.xml", "name": "example"}], "require_keyword": false},
  "webhook": {"keywords": []}
}
```

- **Accounts** (`accounts` / `chats`, plus every group's accounts for that source) decide what an
  adapter fetches.
- **Keywords** (top-level = all sources, per-source = that source) tag a post. Matching is
  case-insensitive on whole words and covers the quoted / replied-to text. `x.keywords` (and only
  those) are also sent to X as stream rules or search queries, so they bring in, and bill you
  for, posts from accounts you do not follow. Top-level keywords never do that.
- **Groups** name a set of accounts across sources plus keywords; a hit adds `group:<name>`.
- Each post carries `matched`, e.g. `["account:example_news", "keyword:tariff", "group:news"]`.
- `"require_keyword": true` in a source section drops posts from that source with no keyword hit.
- `mute` drops posts by account or keyword, from any source.

## The Post shape

```json
{
  "id": "x:1900000000000000002", "seq": 12,
  "source": "x", "source_id": "1900000000000000002", "feed": "@example_account",
  "author": "example_account", "author_name": "Example",
  "text": "full text, links expanded",
  "url": "https://x.com/example_account/status/1900000000000000002",
  "ts": 1795629605.0, "received_ts": 1795629606.2,
  "media": [{"url": "https://...", "kind": "photo", "preview_url": ""}],
  "media_urls": ["https://..."],
  "links": ["https://example.org/story"],
  "quoted":   {"kind": "quote", "author": "...", "text": "...", "url": "...", "media": [], "media_urls": []},
  "reply_to": null,
  "matched": ["account:example_account"]
}
```

`source` is `x`, `telegram`, `telegram_user`, `rss` or `webhook`. `quoted.kind` is `quote`,
`repost` or `forward`. `ts` is unix seconds (0 if the source gave no time). Media `kind` is
`photo`, `video`, `gif`, `thumb` or `file`; Telegram media URLs are local paths on the feeds
endpoint.

### Dedupe

A post is dropped as a duplicate when any of these was already seen:

1. the same `id`;
2. the same real-world post by URL: every X URL form and known mirror maps to `x:<tweet id>`,
   `t.me/<chan>/<n>` to `tg:<chan>/<n>`, other URLs are compared without tracking parameters;
3. the same author saying the same words within 15 minutes (covers relays with no URL).

## Launch from post

`GET /draft?id=<post id>` (or `feeds.launch_draft(post)`) returns:

```json
{
  "draft": true, "sends_anything": false, "engine": "heuristic",
  "suggestions": [{"name": "Moon Dog", "ticker": "MOONDOG", "description": "..."}],
  "images": [{"url": "...", "source": "post", "kind": "photo", "from_author": "someone",
              "local": false, "rights": "not yours by default: check before use"}],
  "image_rights_warning": "These images come from the post itself. They belong to ...",
  "links": {"twitter": "https://x.com/...", "telegram": "", "website": ""},
  "form": {"name": "Moon Dog", "ticker": "MOONDOG", "description": "...", "image_url": "",
           "twitter": "https://x.com/...", "telegram": "", "website": ""},
  "narrative": "@someone: ...",
  "same_post_key": "x:1900000000000000002",
  "same_post_launches": null,
  "warnings": ["..."],
  "post": {}
}
```

- **No transaction is built, nothing is uploaded or signed.** A draft only prefills the form; the
  launcher's dry-run-first flow is still the only path to a transaction.
- **Names** come from `launcher.suggest`, the suggester behind the page's Prepare button. With no
  `ANTHROPIC_API_KEY` that is the keyword heuristic and makes no network call: names from the
  post's own words (cashtags, quoted phrases, capitalised names, hashtags). With
  `ANTHROPIC_API_KEY` set, the post text and up to two of its image URLs are sent to the Anthropic
  API to write the options (`engine` is then the model name); if that fails the heuristic is used
  and a warning says so. The ticker rule is the same either way: the name without spaces if it is
  13 characters or fewer, otherwise its initials.
- **Images** are only the post's own media (then the quoted post's, then the parent's), and always
  come with the rights warning. They belong to whoever made them or appears in them. No image is
  preselected in `form`: choosing one is a decision you make. Profile pictures and banners are
  never offered.
- **`same_post_launches`** is the radar tie-in ("who else launched off this post").
  `radar/samepost.py` indexes the local radar log (`.local/radar.jsonl`) by
  `feeds.same_post_key(<link>)` for every link a row carries (`twitter`, `telegram`, `website`,
  `links`, or the same keys under `metadata`), and the endpoint fills the field with
  `feeds.attach_same_post_launches(draft, rows)`: a list of
  `{mint, ticker, name, launch_ts, buyers, peak_mc_sol, flags}`, `[]` when radar has link data and
  nothing matches. It stays **`null`** when there is no radar log or no row in it carries a link.
  That is the case for rows the scanner writes today: it records each coin's metadata URI but does
  not fetch the metadata, so it has no links to index yet. Posts in `/posts` and `/stream` get a
  `same_post_count` field under the same rule (absent when the answer would be `null`).

## Local endpoint

`python -m feeds serve` listens on `127.0.0.1:8861` (`FEEDS_HOST`, `FEEDS_PORT`).

| Route | Purpose |
|---|---|
| `GET /health` | Per-source state, errors, counts, X budget. Never shows credential values. |
| `GET /posts?limit=&source=&q=&after=&matched=1` | Recent posts, newest first (2,000 kept in memory). |
| `GET /stream` | Server-Sent Events, one `post` event per new post, `id` = `seq`. |
| `GET /draft?id=` / `POST /draft` | Launch draft by post id, by `{"post": {...}}`, or from pasted `{"text", "url", "author", "images"}`. |
| `GET /watchlist` / `PUT /watchlist` | Read or replace the watchlist. |
| `POST /webhook[/<name>]` | Webhook in. |
| `GET /media/telegram/<file_id>` | Telegram image, fetched server-side. Images only, 10 MB max. |

`/stream` with no cursor is live-only. A reconnecting `EventSource` sends `Last-Event-ID` and
gets what it missed; `?after=<seq>` does the same (`?after=0` replays everything in memory).
A comment line is sent every 15 s to keep the connection open.

Because any web page you visit can aim requests at `127.0.0.1`:

- the `Host` header must be a loopback name (blocks DNS rebinding);
- a request with an `Origin` header is refused unless the origin is the launcher UI
  (`http://127.0.0.1:<LAUNCHER_PORT>` / `http://localhost:<LAUNCHER_PORT>`, or
  `FEEDS_ALLOWED_ORIGINS`);
- writes must be `Content-Type: application/json`;
- binding to a non-loopback host is refused without `FEEDS_WEBHOOK_SECRET`, and the secret then
  guards every route.

`python -m web` runs this same endpoint in its own process (same port and settings), so do not
run `python -m feeds serve` next to it: the second one cannot bind the port, and the page says so.

Posts are held in memory only. The files on disk are the watchlist, the cursor file
(`feeds_state.json`: since-ids, cached X user ids, the daily counter, feed ETags) and, if you
use it, the Telethon session.

## Python API

```python
import feeds

hub, runner, watchlist, settings = feeds.create()     # reads .env and the watchlist; starts nothing
hub.on_post(lambda post: print(post.source, post.author, post.text))
runner.start()

post = hub.recent(1)[0]
draft = feeds.launch_draft(post)                      # dict as above; sends nothing
```

`feeds` uses two things from the launcher and nothing else of it: its settings
(`launcher.config.FeedSettings`, re-exported as `feeds.Settings`) and its name suggester
(`launcher.suggest`). It imports no transaction, wallet, web or radar code.

Adapters can be used alone, e.g. `feeds.rss.parse_feed(xml_bytes, feed_url)`,
`feeds.x_api.parse_payload(json_dict)`, `feeds.telegram_bot.parse_update(update)`,
`feeds.webhook.posts_from_body(body)`.

## Settings

Read by `launcher/config.py` from the environment or the repo's `.env`, like every other setting.

| Variable | Default | Meaning |
|---|---|---|
| `X_BEARER_TOKEN` | | X API v2 app-only Bearer token. Unset = X off. |
| `X_FEED_MODE` | `auto` | `auto`, `stream` or `poll`. |
| `X_DAILY_POST_CAP` | `500` | Stop X reads after this many posts per UTC day. `0` = no cap. |
| `TELEGRAM_BOT_TOKEN` | | Bot API token. Unset = bot source off. |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | | Optional Telethon source. |
| `FEEDS_HOST`, `FEEDS_PORT` | `127.0.0.1`, `8861` | Where the local endpoint listens. |
| `FEEDS_WEBHOOK_SECRET` | | Required on `/webhook` when set; required everywhere off loopback. |
| `FEEDS_ALLOWED_ORIGINS` | launcher UI | Comma-separated browser origins allowed to read the feed. |
| `FEEDS_DATA_DIR` | `<LAUNCHER_DATA_DIR>/feeds` | Watchlist, cursors, Telethon session. |
| `FEEDS_WATCHLIST` | `<data dir>/watchlist.json` | Watchlist file. |

## Tests

```
python -m pytest -q tests/test_feeds_adapters.py tests/test_feeds_core.py tests/test_feeds_server.py tests/test_feeds_wiring.py
```

All offline: synthetic payloads in the documented shapes of each API, a scripted HTTP session,
and the local endpoint on a loopback port picked by the OS. No adapter has been run against a
live account in this repo's tests; the first run with real credentials is yours, so start with
`python -m feeds check`, a small watchlist and a low `X_DAILY_POST_CAP`.

## Not done yet

- The radar scanner does not fetch coin metadata, so its rows carry no links and
  `same_post_launches` stays `null` until it does (or until rows with links are written by
  something else). The index and the lookup are in place and tested.
- No adapter has been run against a live X or Telegram account here (see Tests).
