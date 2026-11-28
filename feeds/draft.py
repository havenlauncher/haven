"""draft.py: "launch from post". Turn a Post into a launch DRAFT a person reviews in the form.

A draft is a suggestion and nothing else: this file builds no transaction, uploads nothing,
fetches nothing and signs nothing. The launcher's own dry-run-first flow stays the only way to
send.

The result has the same core keys as the launcher's `/prepare` response (engine, suggestions,
images, links, narrative, warnings) so the web form can consume either one.

TODO(integration): once feeds is wired into the launcher,
  * replace `heuristic()` / `ticker_for()` here with launcher.suggest (and its optional
    model-written names) instead of this stdlib-only copy of the idea;
  * have web/ POST the chosen suggestion + image to the launcher's existing /metadata and
    /simulate routes: a draft never skips the dry run;
  * have radar fill `same_post_launches` (see attach_same_post_launches).
"""
from __future__ import annotations

import re
from collections import Counter

from .models import Post, canonical_key, x_post_id

NAME_MAX = 32
TICKER_MAX = 13        # same rule as launcher/suggest.py: joined name if it fits, else initials

RIGHTS_WARNING = (
    "These images come from the post itself. They belong to whoever made them or appears in them "
    "(the author, a photographer, a brand, a person pictured), not to you. Use one only if you have "
    "the right to. Using someone's artwork, name or likeness without permission, or passing a coin "
    "off as theirs, is on you.")

_STOP = set("""a an the and or but if then so of to in on at by for with from up down out over under again
further once here there when where why how all any both each few more most other some such no nor not only own
same than too very can will just don should now is are was were be been being have has had having do does did
doing i me my we our you your he him his she her it its they them their what which who whom this that these those
am im it's i'm you're dont didnt cant wont isnt arent wasnt rt via amp new like get got one would could also
about into after before because while really still even ever much many lot lots today tomorrow yesterday thing
things gonna wanna going people said says say make made know think want need see look time year years day days
breaking update news just""".split())


def ticker_for(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9 ]", "", name).strip()
    joined = clean.replace(" ", "").upper()
    if len(joined) <= TICKER_MAX:
        return joined
    return "".join(w[0] for w in clean.split() if w).upper()[:TICKER_MAX]


def heuristic(text: str, limit: int = 5, describe: str | None = None) -> list[dict]:
    """Name/ticker/description options from the words of the post. No model, no network.
    `describe` = the text the description is cut from (default: `text`)."""
    t = re.sub(r"https?://\S+", " ", text or "")
    cashtags = re.findall(r"\$([A-Za-z][A-Za-z0-9]{1,12})\b", t)
    tags = re.findall(r"#(\w{3,})", t)
    t2 = re.sub(r"[@#$]\w+", " ", t)
    quoted = [q.strip() for q in re.findall(r"[\"“‘]([^\"”’]{3,30})[\"”’]", t2)]
    caps = [c.strip() for c in re.findall(r"\b(?:[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+){0,2})\b", t2)
            if c.strip().lower() not in _STOP and len(c.strip()) > 2]
    seq = re.findall(r"[A-Za-z][A-Za-z0-9']+", t2)
    words = [w.lower() for w in seq if len(w) > 2 and w.lower() not in _STOP]
    top = [w for w, _ in sorted(Counter(words).items(), key=lambda kv: (-kv[1], -len(kv[0])))]
    bigrams = [f"{a} {b}" for a, b in zip(seq, seq[1:]) if a.lower() not in _STOP and b.lower() not in _STOP]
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


def same_post_key(url: str) -> str:
    """The key radar should index launches by: one value per real post, whatever URL form."""
    return canonical_key(url)


def _links(post: Post) -> dict:
    links = {"twitter": "", "telegram": "", "website": ""}
    candidates = [post.url] + [r.url for r in (post.quoted, post.reply_to) if r and r.url] + list(post.links)
    for u in candidates:
        if not u:
            continue
        if x_post_id(u):
            key = "twitter"
        elif re.match(r"https?://(?:t|telegram)\.me/", u):
            key = "telegram"
        else:
            key = "website"
        if not links[key]:
            links[key] = u
    return links


def _images(post: Post) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for origin, owner, media in (("post", post.author, post.media),
                                 ("quoted", post.quoted.author if post.quoted else "", post.quoted.media if post.quoted else []),
                                 ("reply_to", post.reply_to.author if post.reply_to else "", post.reply_to.media if post.reply_to else [])):
        for m in media:
            url = m.image_url
            if not url or url in seen:
                continue
            seen.add(url)
            out.append({"url": url, "source": origin, "kind": "photo" if m.kind == "photo" else "video_frame",
                        "from_author": owner, "local": url.startswith("/"),
                        "rights": "not yours by default: check before use"})
    return out


def launch_draft(post: Post, limit: int = 5) -> dict:
    """A reviewable launch draft for a post. Sends nothing; `same_post_launches` is left for radar."""
    narrative = f"@{post.author}: {post.text}" if post.author else post.text
    for ref in (post.quoted, post.reply_to):
        if ref and ref.text:
            verb = {"reply": "replying to", "repost": "reposting", "forward": "forwarded from"}.get(ref.kind, "quoting")
            narrative += f"\n\n{verb} @{ref.author}: {ref.text}" if ref.author else f"\n\n{verb}: {ref.text}"
    # Names may come from the quoted/parent post too; the description is the post's own words.
    suggestions = heuristic(post.full_text(), limit=limit, describe=post.text or post.full_text())
    images = _images(post)
    links = _links(post)
    warnings: list[str] = []
    if not suggestions:
        warnings.append("no name could be drawn from the post text: type one")
    if images:
        warnings.append(RIGHTS_WARNING)
    else:
        warnings.append("the post has no image: add your own")
    if post.author:
        warnings.append(f"Linking a post does not mean @{post.author} endorses the coin: do not imply it.")
    first = suggestions[0] if suggestions else {"name": "", "ticker": "", "description": ""}
    return {
        "draft": True,
        "sends_anything": False,
        "engine": "heuristic",
        "post": post.to_dict(),
        "suggestions": suggestions,
        "images": images,
        "image_rights_warning": RIGHTS_WARNING if images else "",
        "links": links,
        "narrative": narrative,
        # Prefilled form values. No image is preselected: picking one is a rights decision.
        "form": {"name": first["name"], "ticker": first["ticker"], "description": first["description"],
                 "image_url": "", **links},
        # Radar tie-in ("who else launched off this post"). None = not looked up yet.
        # TODO(integration): radar fills this via attach_same_post_launches(draft, launches).
        "same_post_key": same_post_key(post.url),
        "same_post_launches": None,
        "warnings": warnings,
    }


def draft_from_text(text: str, url: str = "", author: str = "", images: list[str] | None = None) -> dict:
    """Same draft for a pasted post (no adapter involved)."""
    from .webhook import post_from_json
    post = post_from_json({"text": text or " ", "url": url, "author": author, "media": images or []},
                          feed="manual")
    if post is None:
        raise ValueError("give some text or an image")
    post.text = (text or "").strip()
    tid = x_post_id(url)
    if tid:
        post.source, post.source_id = "x", tid
    return launch_draft(post)


def attach_same_post_launches(draft: dict, launches: list[dict]) -> dict:
    """Fill the radar placeholder. `launches` = radar rows for coins that link the same post,
    e.g. [{"mint": "...", "ticker": "...", "launch_ts": 0, "buyers": 0}]. Returns a new draft."""
    out = dict(draft)
    out["same_post_launches"] = list(launches)
    if launches:
        out["warnings"] = list(draft.get("warnings") or []) + [
            f"{len(launches)} coin(s) already launched off this post."]
    return out
