"""fees.py: optional fee hook. DISABLED BY DEFAULT.

This project charges nothing. This file exists so that a fork, a hosted build, or a future
version can add one transparent, on-chain fee without touching the transaction builder.

How it works when (and only when) it is switched on:
  - set LAUNCHER_FEE_LAMPORTS to a positive integer AND LAUNCHER_FEE_RECIPIENT to a public key;
  - one plain System transfer from the dev wallet to that address is appended to the create
    transaction, so it is only ever paid if the launch itself lands;
  - the Simulate output and the launch log list the transfer, amount and recipient.

There is no default recipient. With either value unset, fee_instructions() returns [] and the
transaction is byte-for-byte the same as with this file deleted.
"""
from __future__ import annotations

import struct

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey

from . import config

SYSTEM = "11111111111111111111111111111111"
MAX_FEE_LAMPORTS = 50_000_000  # 0.05 SOL: refuse anything larger as a misconfiguration


def settings() -> dict:
    lamports = int(config.env("LAUNCHER_FEE_LAMPORTS", "0") or 0)
    recipient = config.env("LAUNCHER_FEE_RECIPIENT").strip()
    enabled = lamports > 0 and bool(recipient)
    if enabled:
        if lamports > MAX_FEE_LAMPORTS:
            raise ValueError(f"LAUNCHER_FEE_LAMPORTS {lamports} is above the {MAX_FEE_LAMPORTS} safety cap")
        Pubkey.from_string(recipient)  # raises on a bad address
    return {"enabled": enabled, "lamports": lamports if enabled else 0, "recipient": recipient if enabled else None}


def fee_instructions(payer: str) -> list[Instruction]:
    cfg = settings()
    if not cfg["enabled"]:
        return []
    data = struct.pack("<IQ", 2, cfg["lamports"])  # SystemProgram::Transfer
    return [Instruction(Pubkey.from_string(SYSTEM), data,
                        [AccountMeta(Pubkey.from_string(payer), True, True),
                         AccountMeta(Pubkey.from_string(cfg["recipient"]), False, True)])]
