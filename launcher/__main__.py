"""Command line: python -m launcher <command>

  wallet new [--label L]     generate a fresh local dev wallet (prints the public key only)
  wallet list                public keys and balances
  pinata-check               verify PINATA_JWT without uploading
  upload ...                 pin image + metadata, print the metadataUri
  create ...                 build + simulate one create. DRY RUN unless --send is given.

Dry run first, always:
  python -m launcher create --name "My Coin" --ticker MYCOIN --offline      # no network at all
  python -m launcher create --name "My Coin" --ticker MYCOIN --dry-run      # build + simulateTransaction
  python -m launcher create --name "My Coin" --ticker MYCOIN --uri <metadataUri> --wallet 1 --send
"""
from __future__ import annotations

import argparse
import json
import sys

from solders.keypair import Keypair

from . import config, create, meta, wallets
from . import pumptx as T


def _print_info(info: dict, verbose: bool) -> None:
    ok = info.get("ok")
    head = "BUILT (offline, not simulated)" if info.get("offline") else ("SIM OK" if ok else f"SIM FAIL {json.dumps(info.get('err'))}")
    print(f"{head} · tx v{info['tx_version']} {info['tx_bytes']} bytes · CU limit {info['cu_limit']}"
          + (f" · {info.get('units')} CU used" if info.get("units") else ""))
    print(f"mint (throwaway unless sending): {info['mint']}")
    print(f"dev wallet: {info['wallet']}" + (f" · {info['wallet_sol']:.4f} SOL · simulated payer: {info['simulated_payer']}"
                                              if "wallet_sol" in info else ""))
    for ix in info["instructions"]:
        print(f"  ix: {ix}")
    if info.get("dev_buy"):
        d = info["dev_buy"]
        print(f"dev buy: {d['ui_tokens']:,.0f} tokens ({d['pct_supply']}% of supply), max {d['max_sol_cost']} SOL")
    print(f"fee hook: {'ON ' + str(info['fee_hook']) if info['fee_hook']['enabled'] else 'off'}")
    if info.get("est_cost_sol") is not None:
        print(f"estimated cost: {info['est_cost_sol']:.6f} SOL (need about {info['est_need_sol']} SOL in the wallet)")
    for w in info.get("warnings") or []:
        print(f"  ! {w}")
    if verbose or (ok is False):
        for line in (info.get("logs") or [])[-(200 if verbose else 12):]:
            print(f"    {line}")


def cmd_wallet(a) -> int:
    if a.action == "new":
        w = wallets.new(a.label or "")
        print(f"new wallet #{w['id']}: {w['pubkey']}")
        print(f"stored locally in {config.WALLETS_FILE} (git-ignored). Back that file up; nobody else has the key.")
        return 0
    rows = wallets.rows()
    if not rows:
        print("no wallets yet: python -m launcher wallet new")
        return 0
    for w in rows:
        try:
            sol = f"{T.balance(w['pubkey']) / 1e9:.4f} SOL"
        except Exception as e:  # noqa: BLE001
            sol = f"balance unavailable ({type(e).__name__})"
        print(f"#{w['id']}  {w['pubkey']}  {sol}  {w['label']}")
    return 0


def _variant(a) -> dict:
    return {"name": a.name, "ticker": a.ticker, "description": a.description or "", "twitter": a.twitter or "",
            "telegram": a.telegram or "", "website": a.website or ""}


def _upload(a) -> str:
    v, _ = create.validate(_variant(a))
    if a.image.startswith(("http://", "https://")):
        img = meta.load_image(a.image)
    else:
        img = meta.load_image_file(a.image)
    up = meta.upload(v, image=img)
    return up["metadataUri"]


def cmd_upload(a) -> int:
    print(_upload(a))
    return 0


def cmd_create(a) -> int:
    v = _variant(a)
    print(f"NOTICE: {create.BLOCK0_NOTICE}")
    print("        This launcher buys only from the dev wallet, inside the create transaction.\n")
    if a.offline:
        res = create.build_offline(v, uri=a.uri, priority_sol=a.priority, cu_limit=a.cu_limit)
        _print_info(res["info"], a.verbose)
        print("\nNothing was signed or sent.")
        return 0

    uri = a.uri
    user = None
    if a.wallet is not None:
        w = next((r for r in wallets.rows() if r["id"] == a.wallet), None)
        if not w:
            print(f"wallet #{a.wallet} not found (python -m launcher wallet list)", file=sys.stderr)
            return 2
        user = w["pubkey"]

    if not a.send:
        # ---- DRY RUN: no private key is read, nothing is signed with a real key, nothing is sent ----
        notes = []
        if not user:
            user = str(Keypair().pubkey())
            notes.append("no --wallet given: simulated with a throwaway public key")
        if not uri:
            uri = create.PLACEHOLDER_URI
            notes.append("no --uri given: simulated with a placeholder metadataUri")
        res = create.build_and_simulate(v, user, Keypair(), uri, a.dev_buy, a.priority, a.cu_limit)
        res["info"]["warnings"] += notes
        _print_info(res["info"], a.verbose)
        print("\nDRY RUN: nothing was sent. Add --send (with --wallet and --uri) to launch for real.")
        return 0 if res["info"]["ok"] else 1

    # ---- SEND ----
    if user is None:
        print("--send needs --wallet <id>", file=sys.stderr)
        return 2
    if not uri:
        if not a.image:
            print("--send needs --uri <metadataUri>, or --image <file|url> with PINATA_JWT set", file=sys.stderr)
            return 2
        uri = _upload(a)
        print(f"metadata uploaded: {uri}")
    res = create.build_and_simulate(v, user, Keypair(), uri, a.dev_buy, a.priority, a.cu_limit)
    _print_info(res["info"], a.verbose)
    info = res["info"]
    if not info["ok"] or info["simulated_payer"] != "dev wallet":
        print("\nNot sending: the simulation must pass with the dev wallet itself as payer.", file=sys.stderr)
        return 1
    tick = res["v"]["ticker"]
    print(f"\nThis sends a REAL transaction on {config.rpc_label()} RPC from wallet #{a.wallet} ({user}).")
    print("It cannot be undone. You are responsible for what you launch.")
    print(create.BLOCK0_NOTICE)
    typed = input(f'Type the ticker "{tick}" to confirm: ').strip()
    if typed != tick:
        print("Not confirmed. Nothing was sent.")
        return 1
    out = create.launch(v, a.wallet, uri, a.dev_buy, a.priority, a.cu_limit, use_vanity=not a.no_vanity,
                        allow_reuse=a.allow_reuse)
    if out["ok"]:
        print(f"LAUNCHED {out['mint']}\n{out['pump_url']}\n{out['solscan']}")
        return 0
    print(f"send failed: {out['error']} (sig {out['sig']})", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m launcher", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("wallet", help="local dev wallets")
    w.add_argument("action", choices=["new", "list"])
    w.add_argument("--label", default="")
    w.set_defaults(fn=cmd_wallet)

    sub.add_parser("pinata-check", help="verify PINATA_JWT").set_defaults(fn=lambda a: print("pinata:", meta.check()) or 0)

    def coin_args(p):
        p.add_argument("--name", required=True, help="coin name (<= 32 bytes)")
        p.add_argument("--ticker", required=True, help="ticker (<= 13 bytes)")
        p.add_argument("--description", default="")
        p.add_argument("--twitter", default="")
        p.add_argument("--telegram", default="")
        p.add_argument("--website", default="")

    u = sub.add_parser("upload", help="pin image + metadata JSON (needs PINATA_JWT), print the metadataUri")
    coin_args(u)
    u.add_argument("--image", required=True, help="local image file or http(s) URL")
    u.set_defaults(fn=cmd_upload)

    c = sub.add_parser("create", help="build + simulate one create; sends only with --send")
    coin_args(c)
    c.add_argument("--uri", help="existing metadataUri")
    c.add_argument("--image", help="image file or URL to upload when sending without --uri")
    c.add_argument("--wallet", type=int, help="local wallet id (python -m launcher wallet list)")
    c.add_argument("--dev-buy", type=float, default=0.0, help="SOL the dev wallet buys in the same tx (default 0)")
    c.add_argument("--priority", type=float, default=create.DEFAULT_PRIORITY_SOL, help="priority fee, SOL total")
    c.add_argument("--cu-limit", type=int, default=create.DEFAULT_CU_LIMIT)
    c.add_argument("--dry-run", action="store_true", help="build + simulate, never send (this is the default)")
    c.add_argument("--offline", action="store_true", help="build only: no network, no simulation, no dev buy")
    c.add_argument("--send", action="store_true", help="really launch (asks you to type the ticker)")
    c.add_argument("--no-vanity", action="store_true", help="use a random mint instead of the vanity pool")
    c.add_argument("--allow-reuse", action="store_true", help="allow a wallet that already launched from this install")
    c.add_argument("-v", "--verbose", action="store_true", help="print all simulation logs")
    c.set_defaults(fn=cmd_create)

    a = ap.parse_args(argv)
    if getattr(a, "send", False) and (getattr(a, "dry_run", False) or getattr(a, "offline", False)):
        ap.error("--send cannot be combined with --dry-run or --offline")
    try:
        return int(a.fn(a) or 0)
    except (ValueError, meta.MetaError, T.s.RpcError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
