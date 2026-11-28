"""meta.py: image + metadata JSON -> metadataUri, in the same JSON shape pump.fun's create page writes.

Provider: Pinata (PINATA_JWT in the environment or the local .env). It pins the image, then a JSON
  {name, symbol, description, showName, image, createdOn, twitter?, telegram?, website?}.
The free Pinata plan is enough.

No JWT? Pin the image and JSON anywhere you like and pass the resulting metadataUri instead
(`--uri` on the CLI, or the metadataUri box in the local UI). Upload is never required.

  python -m launcher pinata-check          # verify the JWT works (no upload)
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re

import requests

from . import config

PINATA_FILES = "https://uploads.pinata.cloud/v3/files"
PINATA_AUTH_TEST = "https://api.pinata.cloud/data/testAuthentication"
MAX_IMAGE_BYTES = 15 * 1024 * 1024


class MetaError(Exception):
    pass


def _jwt() -> str:
    jwt = os.environ.get("PINATA_JWT")
    if not jwt:
        raise MetaError("PINATA_JWT not set (put it in .env, or pass an existing metadataUri instead)")
    return jwt


def have_pinata() -> bool:
    return bool(os.environ.get("PINATA_JWT"))


def check() -> str:
    """Verify the JWT without uploading anything."""
    r = requests.get(PINATA_AUTH_TEST, headers={"Authorization": f"Bearer {_jwt()}"}, timeout=20)
    if r.status_code >= 300:
        raise MetaError(f"pinata auth check HTTP {r.status_code}")
    return (r.json() or {}).get("message", "ok")


def _ext(mime: str) -> str:
    return mime.split("/")[-1].replace("jpeg", "jpg").split("+")[0]


def load_image_file(path: str) -> tuple[bytes, str, str]:
    """Local file -> (bytes, filename, mime). CLI only; the web UI sends uploads as data: URLs."""
    mime = mimetypes.guess_type(path)[0] or "image/png"
    if not mime.startswith("image/"):
        raise MetaError(f"not an image ({mime})")
    with open(path, "rb") as f:
        data = f.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise MetaError("image > 15 MB")
    return data, "image." + _ext(mime), mime


def load_image(src: str) -> tuple[bytes, str, str]:
    """src = http(s) URL or data: URL. Returns (bytes, filename, mime)."""
    if src.startswith("data:"):
        m = re.match(r"data:([\w/+.-]+);base64,(.*)$", src, re.S)
        if not m:
            raise MetaError("bad data URL")
        mime = m.group(1)
        if not mime.startswith("image/"):
            raise MetaError(f"not an image ({mime})")
        return base64.b64decode(m.group(2)), "image." + _ext(mime), mime
    if not src.startswith(("http://", "https://")):
        raise MetaError("image must be an http(s) URL or an uploaded file")
    r = requests.get(src, timeout=20, headers={"User-Agent": config.USER_AGENT})
    r.raise_for_status()
    mime = r.headers.get("content-type", "image/png").split(";")[0]
    if not mime.startswith("image/"):
        raise MetaError(f"not an image ({mime})")
    if len(r.content) > MAX_IMAGE_BYTES:
        raise MetaError("image > 15 MB")
    return r.content, "image." + _ext(mime), mime


def _pinata_put(jwt: str, name: str, data: bytes, mime: str) -> str:
    r = requests.post(PINATA_FILES, headers={"Authorization": f"Bearer {jwt}"}, timeout=60,
                      files={"file": (name, data, mime)}, data={"network": "public", "name": name})
    if r.status_code >= 300:
        raise MetaError(f"pinata HTTP {r.status_code}: {r.text[:200]}")
    cid = ((r.json() or {}).get("data") or {}).get("cid")
    if not cid:
        raise MetaError("pinata returned no cid")
    return cid


def build_metadata(v: dict, image_uri: str) -> dict:
    meta = {"name": v.get("name", ""), "symbol": v.get("ticker", ""), "description": v.get("description", ""),
            "showName": True, "image": image_uri, "createdOn": "https://pump.fun"}
    for k in ("twitter", "telegram", "website"):
        if v.get(k):
            meta[k] = v[k]
    return meta


def upload_pinata(v: dict, img: tuple[bytes, str, str]) -> dict:
    jwt = _jwt()
    data, fname, mime = img
    img_cid = _pinata_put(jwt, fname, data, mime)
    meta = build_metadata(v, config.IPFS_GATEWAY + img_cid)
    meta_cid = _pinata_put(jwt, "metadata.json", json.dumps(meta).encode(), "application/json")
    return {"provider": "pinata", "metadataUri": config.IPFS_GATEWAY + meta_cid, "metadata": meta}


def upload(v: dict, provider: str | None = None, image: tuple[bytes, str, str] | None = None) -> dict:
    """v = {name, ticker, description, image, twitter, telegram, website}. Returns {metadataUri, metadata}."""
    provider = (provider or "auto").lower()
    if provider not in ("auto", "pinata"):
        raise MetaError(f"unknown provider {provider}")
    if image is None:
        if not v.get("image"):
            raise MetaError("no image given")
        image = load_image(v["image"])
    return upload_pinata(v, image)
