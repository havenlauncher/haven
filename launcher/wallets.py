"""wallets.py: local dev wallets. Keys are generated here, stored here, and used only to sign.

File: <data dir>/wallets.json (git-ignored), a list of {id, pubkey, secret, label, created_at}.
Only two functions ever touch a secret: new() writes one, keypair() reads one for signing.
Nothing in this project logs, prints, returns over HTTP, or uploads a secret.
"""
from __future__ import annotations

import json
import os
import time

from solders.keypair import Keypair

from . import config


def _read() -> list[dict]:
    try:
        with open(config.WALLETS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def _write(rows: list[dict]) -> None:
    config.data_dir()
    tmp = config.WALLETS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)
    try:
        os.chmod(tmp, 0o600)  # best effort; on Windows rely on the user profile's ACLs
    except OSError:
        pass
    os.replace(tmp, config.WALLETS_FILE)


def rows() -> list[dict]:
    """Public view: never includes the secret."""
    return [{"id": r.get("id"), "pubkey": r.get("pubkey"), "label": r.get("label") or "",
             "created_at": r.get("created_at")} for r in _read()]


def new(label: str = "") -> dict:
    """Generate a fresh dev wallet and store it locally. Returns the public view only."""
    all_rows = _read()
    kp = Keypair()
    row = {"id": max([int(r.get("id") or 0) for r in all_rows], default=0) + 1, "pubkey": str(kp.pubkey()),
           "secret": str(kp), "label": (label or "")[:40], "created_at": int(time.time())}
    all_rows.append(row)
    _write(all_rows)
    return {k: v for k, v in row.items() if k != "secret"}


def keypair(wallet_id: int) -> Keypair:
    """Only callers: the confirmed send paths. Never log the return value or the row."""
    for r in _read():
        if r.get("id") == wallet_id:
            kp = Keypair.from_base58_string(r["secret"])
            if str(kp.pubkey()) != r.get("pubkey"):
                raise ValueError("wallet file pubkey/secret mismatch")
            return kp
    raise ValueError("wallet not found")
