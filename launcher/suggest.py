"""suggest.py: post/narrative text -> {name, ticker, description} x5 + image candidates + links.

Optional convenience for filling in the form. Uses a keyword heuristic by default; if
ANTHROPIC_API_KEY is set (and the `anthropic` package is installed) a model writes the options.
Public posts are read through api.fxtwitter.com: no X credentials, no private feeds.

You are responsible for what you launch: do not use other people's names, likenesses or artwork
without the right to, and do not pass a coin off as an existing project.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter

import requests

from . import config

UA = config.USER_AGENT
MODEL = config.env("LAUNCHER_MODEL", "claude-sonnet-5-5")

NAME_MAX = 32
TICKER_MAX = 13

STOP = set("""a an the and or but if then so of to in on at by for with from up down out over under again
further once here there when where why how all any both each few more most other some such no nor not only own
same than too very can will just don should now is are was were be been being have has had having do does did
doing i me my we our you your he him his she her it its they them their what which who whom this that these those
am im it's i'm you're dont didnt cant wont isnt arent wasnt rt via amp new like get got one would could also
about into after before because while really still even ever much many lot lots today tomorrow yesterday thing
things gonna wanna going people said says say make made know think want need see look time year years day days
breaking update news just""".split())


def tweet_id(url: str) -> str | None:
    m = re.search(r"(?:twitter|x)\.com/[^/]+/status(?:es)?/(\d+)", url or "")
    return m.group(1) if m else (url if (url or "").isdigit() else None)


def fetch_tweet(url: str) -> dict:
    """Public tweet JSON via api.fxtwitter.com (no X credentials used)."""
    tid = tweet_id(url)
    if not tid:
        raise ValueError("not a tweet URL")
    r = requests.get(f"https://api.fxtwitter.com/i/status/{tid}", timeout=15, headers={"User-Agent": UA})
    r.raise_for_status()
    t = (r.json() or {}).get("tweet") or {}
    if not t:
        raise ValueError("tweet not found")

    def photos(tw: dict) -> list[str]:
        m = tw.get("media") or {}
        out = [p.get("url") for p in (m.get("photos") or []) if p.get("url")]
        out += [v.get("thumbnail_url") for v in (m.get("videos") or []) if v.get("thumbnail_url")]
        return out

    q = t.get("quote") or {}
    a = t.get("author") or {}
    return {"id": tid, "url": t.get("url") or url, "text": t.get("text") or "",
            "author": a.get("screen_name"), "author_name": a.get("name"),
            "media": photos(t), "quote_text": q.get("text") or "", "quote_media": photos(q) if q else [],
            "quote_author": (q.get("author") or {}).get("screen_name") if q else None,
            "banner": a.get("banner_url"), "avatar": a.get("avatar_url")}


# ---- ticker rule: name without spaces, uppercased, if <= 13 chars; otherwise the initials ----
def ticker_for(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9 ]", "", name).strip()
    joined = clean.replace(" ", "").upper()
    if len(joined) <= TICKER_MAX:
        return joined
    return "".join(w[0] for w in clean.split() if w).upper()[:TICKER_MAX]


def heuristic(text: str, author: str | None = None, limit: int = 5, describe: str | None = None) -> list[dict]:
    """Name/ticker/description options from the words of the post. No model, no network.
    `describe` = the text the description is cut from (default: `text`). [] if no name can be drawn."""
    t = re.sub(r"https?://\S+", " ", text or "")
    cashtags = re.findall(r"\$([A-Za-z][A-Za-z0-9]{1,12})\b", t)
    tags = re.findall(r"#(\w{3,})", t)
    t2 = re.sub(r"[@#$]\w+", " ", t)
    quoted = [q.strip() for q in re.findall(r"[\"“‘]([^\"”’]{3,30})[\"”’]", t2)]
    caps = [c.strip() for c in re.findall(r"\b(?:[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+){0,2})\b", t2)
            if c.strip().lower() not in STOP and len(c.strip()) > 2]
    seq = re.findall(r"[A-Za-z][A-Za-z0-9']+", t2)
    words = [w.lower() for w in seq if len(w) > 2 and w.lower() not in STOP]
    top = [w for w, _ in sorted(Counter(words).items(), key=lambda kv: (-kv[1], -len(kv[0])))]
    bigrams = [f"{a} {b}" for a, b in zip(seq, seq[1:]) if a.lower() not in STOP and b.lower() not in STOP]
    whole = re.sub(r"\s+", " ", t2).strip(" .!?:-")
    whole_c = [whole] if 3 <= len(whole) <= NAME_MAX else []

    pool: list[str] = []
    seen: set[str] = set()
    for c in cashtags + quoted + caps + tags + whole_c + bigrams[:4] + top[:6]:
        c = " ".join(w[:1].upper() + w[1:] for w in c.split())
        key = re.sub(r"[^a-z0-9]", "", c.lower())
        if key and key not in seen and len(c) <= NAME_MAX and ticker_for(c):
            seen.add(key)
            pool.append(c)
    desc = re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", (describe if describe is not None else text) or "")).strip()
    desc = desc[:180] + "…" if len(desc) > 180 else desc
    return [{"name": n, "ticker": ticker_for(n), "description": desc} for n in pool[:limit]]


SCHEMA = {
    "type": "object",
    "properties": {"suggestions": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "ticker": {"type": "string"}, "description": {"type": "string"}},
        "required": ["name", "ticker", "description"], "additionalProperties": False}}},
    "required": ["suggestions"], "additionalProperties": False}

PROMPT = """You name pump.fun coins for a narrative. Give 5 distinct options for the narrative below.
Rules: name <= 32 chars, the phrase people will actually repeat from the post (not a pun on the pun);
ticker: the name with spaces removed, uppercased, if that is <= 13 chars, otherwise the initials;
description: one or two plain sentences (<= 200 chars) saying what happened, no hype words, no emojis,
no claims of utility, no promises of returns. Vary the angle across the 5 options.

Narrative:
{body}"""


def claude(text: str, images: list[str]) -> list[dict]:
    import anthropic  # local import: optional dependency path
    client = anthropic.Anthropic()
    content: list = []
    for u in images[:2]:
        if u.startswith("http"):
            content.append({"type": "image", "source": {"type": "url", "url": u}})
    content.append({"type": "text", "text": PROMPT.format(body=text[:4000])})
    kw = dict(model=MODEL, max_tokens=4000, messages=[{"role": "user", "content": content}],
              output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}})
    try:
        resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
    except (TypeError, anthropic.BadRequestError):
        resp = client.messages.create(**kw)
    if resp.stop_reason == "refusal":
        raise RuntimeError("model declined")
    txt = next((b.text for b in resp.content if b.type == "text"), "")
    sug = json.loads(txt)["suggestions"]
    out = []
    for x in sug[:5]:
        name = str(x.get("name", ""))[:32].strip()
        if name:
            tk = re.sub(r"[^A-Za-z0-9]", "", str(x.get("ticker") or "")).upper()
            if not tk or len(tk) > 13:
                tk = ticker_for(name)  # enforce the ticker rule the model sometimes ignores
            out.append({"name": name, "ticker": tk,
                        "description": str(x.get("description", ""))[:400]})
    return out


def suggestions(body: str, images: list[str] | None = None, raw: str | None = None,
                describe: str | None = None, limit: int = 5) -> tuple[str, list[dict], list[str]]:
    """(engine, options, warnings). The one suggester behind both the Prepare button and the feed's
    "launch from post" draft. With ANTHROPIC_API_KEY set the model writes the options from `body`
    (and up to two http image URLs); otherwise, or if that fails, the keyword heuristic reads
    `raw` (default `body`). No key = no network call."""
    warnings: list[str] = []
    if os.environ.get("ANTHROPIC_API_KEY") and (body or "").strip():
        try:
            out = claude(body, list(images or []))[:limit]
            if out:
                return MODEL, out, warnings
        except Exception as e:  # noqa: BLE001
            warnings.append(f"claude failed ({type(e).__name__}: {str(e)[:160]}), used heuristic")
    return "heuristic", heuristic(raw if raw is not None else body, limit=limit, describe=describe), warnings


def prepare(tweet_url: str | None, text: str | None, images: list[str] | None) -> dict:
    tw = None
    warnings: list[str] = []
    if tweet_url:
        try:
            tw = fetch_tweet(tweet_url)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"tweet fetch failed: {e}")
    body = (text or "").strip()
    if tw:
        body = (body + "\n\n" if body else "") + f"@{tw['author']}: {tw['text']}"
        if tw["quote_text"]:
            body += f"\n\nquoting @{tw['quote_author']}: {tw['quote_text']}"
    if not body:
        raise ValueError("give a tweet_url or text")
    # image candidates: passed URLs, tweet media, quoted media, author banner (then avatar)
    cands: list[dict] = []
    seen = set()
    for src, lst in (("passed", images or []), ("tweet", (tw or {}).get("media") or []),
                     ("quote", (tw or {}).get("quote_media") or []),
                     ("banner", [tw["banner"]] if tw and tw.get("banner") else []),
                     ("avatar", [tw["avatar"].replace("_200x200", "_400x400")] if tw and tw.get("avatar") else [])):
        for u in lst:
            if u and u not in seen:
                seen.add(u)
                cands.append({"url": u, "source": src})
    raw = "\n".join(x for x in [(text or "").strip(), (tw or {}).get("text", ""), (tw or {}).get("quote_text", "")] if x)
    engine, sugg, warn = suggestions(body, [c["url"] for c in cands if c["source"] in ("tweet", "quote", "passed")],
                                     raw=raw or body)
    warnings += warn
    if not sugg:
        sugg = [{"name": "Narrative", "ticker": "NARRATIVE", "description": ""}]
    links = {"twitter": (tw or {}).get("url") or (tweet_url or ""), "telegram": "", "website": ""}
    return {"engine": engine, "suggestions": sugg, "images": cands, "links": links, "tweet": tw,
            "narrative": body, "warnings": warnings}
