"""draft.py: "launch from post". Turn a Post into a launch DRAFT a person reviews in the form.

A draft is a suggestion and nothing else: this file builds no transaction, uploads nothing,
fetches nothing and signs nothing. The launcher's own dry-run-first flow stays the only way to
send.

The result has the same core keys as the launcher's `/prepare` response (engine, suggestions,
images, links, narrative, warnings) so the web form can consume either one.

Names come from launcher.suggest, the same suggester the Prepare button uses: a keyword heuristic
with no network, or, only when ANTHROPIC_API_KEY is set, model-written options (the post text and
up to two of its image URLs then go to the Anthropic API, exactly as with Prepare).

The web page hands the chosen suggestion and image to the launcher's existing /metadata and
/simulate routes: a draft never skips the dry run. Radar fills `same_post_launches` through
attach_same_post_launches (see radar/samepost.py).
"""
from __future__ import annotations

import re

from launcher import suggest
from launcher.suggest import NAME_MAX, TICKER_MAX, heuristic, ticker_for  # noqa: F401  (re-exported)

from .models import Post, canonical_key, x_post_id

RIGHTS_WARNING = (
    "These images come from the post itself. They belong to whoever made them or appears in them "
    "(the author, a photographer, a brand, a person pictured), not to you. Use one only if you have "
    "the right to. Using someone's artwork, name or likeness without permission, or passing a coin "
    "off as theirs, is on you.")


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
    images = _images(post)
    links = _links(post)
    # Names may come from the quoted/parent post too; the description is the post's own words.
    engine, suggestions, warnings = suggest.suggestions(
        narrative, [i["url"] for i in images], raw=post.full_text(),
        describe=post.text or post.full_text(), limit=limit)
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
        "engine": engine,
        "post": post.to_dict(),
        "suggestions": suggestions,
        "images": images,
        "image_rights_warning": RIGHTS_WARNING if images else "",
        "links": links,
        "narrative": narrative,
        # Prefilled form values. No image is preselected: picking one is a rights decision.
        "form": {"name": first["name"], "ticker": first["ticker"], "description": first["description"],
                 "image_url": "", **links},
        # Radar tie-in ("who else launched off this post"). None = not looked up (no radar data).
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
