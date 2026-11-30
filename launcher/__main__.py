"""Command line: python -m launcher <command>

  wallet new [--label L]     generate a fresh local dev wallet (prints the public key only)
  wallet list                public keys and SOL balances
  wallet balances            SOL, tokens, empty token accounts and claimable creator fees
  wallet close-empty         close zero-balance token accounts, rent back to the wallet
  wallet sweep               move SOL / tokens from a local wallet to an address you type
  quotes                     the assets a coin can be paired with (read from chain)
  pinata-check               verify PINATA_JWT without uploading
  upload ...                 pin image + metadata, print the metadataUri
  create ...                 build + simulate one create. DRY RUN unless --send is given.
  fees status|claim|claim-all|claim-cashback|share|distribute     creator fees

Everything that moves anything is a DRY RUN (build + simulateTransaction) unless --send is given,
and --send always asks you to type a confirmation first.

Dry run first, always:
  python -m launcher create --name "My Coin" --ticker MYCOIN --offline      # no network at all
  python -m launcher create --name "My Coin" --ticker MYCOIN --dry-run      # build + simulateTransaction
  python -m launcher create --name "My Coin" --ticker MYCOIN --quote USDC --dev-buy 5 --dry-run
  python -m launcher create --name "My Coin" --ticker MYCOIN --uri <metadataUri> --wallet 1 --send
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from solders.keypair import Keypair

from . import config, create, meta, ops, quotes, wallets
from . import feetools as F
from . import pumptx as T


def _print_info(info: dict, verbose: bool) -> None:
    ok = info.get("ok")
    head = "BUILT (offline, not simulated)" if info.get("offline") else (
        "SIM OK" if ok else f"SIM FAIL {info.get('err_name') or json.dumps(info.get('err'))}")
    print(f"{head} | tx v{info['tx_version']} {info['tx_bytes']} bytes | CU limit {info['cu_limit']}"
          + (f" | {info.get('units')} CU used" if info.get("units") else ""))
    print(f"mint (throwaway unless sending): {info['mint']}")
    print(f"dev wallet: {info['wallet']}" + (f" | {info['wallet_sol']:.4f} SOL | simulated payer: {info['simulated_payer']}"
                                              if "wallet_sol" in info else ""))
    pair, o = info.get("pair") or {}, info.get("options") or {}
    if pair:
        extra = "" if pair["source"] == "sol" else f" | mint {pair['mint']} | new coin depth {pair['depth']}"
        print(f"pair: {pair['symbol']} ({pair['source']}){extra}")
    flags = [k for k in ("mayhem", "cashback", "holder_reward") if o.get(k)]
    if o.get("creator_fee_bps"):
        flags.append(f"creator_fee_bps={o['creator_fee_bps']}")
    if o.get("creator"):
        flags.append(f"creator={o['creator']}")
    if flags:
        print("options: " + ", ".join(flags))
    for ix in info["instructions"]:
        print(f"  ix: {ix}")
    if info.get("dev_buy"):
        d = info["dev_buy"]
        if d.get("asset", "SOL") == "SOL":
            print(f"dev buy: {d['ui_tokens']:,.0f} tokens ({d['pct_supply']}% of supply), max {d['max_sol_cost']} SOL")
        else:
            print(f"dev buy: spend {d['spend']:g} {d['asset']} for about {d['ui_tokens']:,.0f} tokens "
                  f"({d['pct_supply']}% of supply), at least {d['min_tokens_out'] / 1e6:,.0f}")
        if d.get("sim_tokens") is not None:
            print(f"         simulation: {d['sim_ui_tokens']:,.0f} tokens bought")
    sc = info.get("sim_create")
    if sc:
        print(f"simulated coin: creator {sc['creator']} | quote reserves {sc['virtual_quote_reserves']} | "
              f"depth {sc['depth']} | creator fee {sc['creator_fee_bps']} bps | mayhem {sc['is_mayhem_mode']} | "
              f"holder rewards {sc['is_holder_reward']}")
    print(f"fee hook: {'ON ' + str(info['fee_hook']) if info['fee_hook']['enabled'] else 'off'}")
    if info.get("est_cost_sol") is not None:
        print(f"estimated cost: {info['est_cost_sol']:.6f} SOL (need about {info['est_need_sol']} SOL in the wallet)")
    for w in info.get("warnings") or []:
        print(f"  ! {w}")
    if verbose or (ok is False):
        for line in (info.get("logs") or [])[-(200 if verbose else 12):]:
            print(f"    {line}")


def _wallet(wid: int | None) -> dict | None:
    if wid is None:
        return None
    w = next((r for r in wallets.rows() if r["id"] == wid), None)
    if not w:
        raise ValueError(f"wallet #{wid} not found (python -m launcher wallet list)")
    return w


def _confirm(word: str, what: str) -> bool:
    print(f"\nThis sends REAL transaction(s) on {config.rpc_label()} RPC: {what}")
    print("It cannot be undone.")
    return input(f'Type "{word}" to confirm: ').strip() == word


def _print_plan(p: dict, verbose: bool = False) -> None:
    if p.get("nothing"):
        print("nothing to do")
        return
    head = "SIM OK" if p["ok"] else f"SIM FAIL {p.get('err_name') or json.dumps(p.get('err'))}"
    print(f"{head} | {p['tx_bytes']} bytes | {p.get('units')} CU | payer {p['payer']} | fee {p['fee_sol']:.6f} SOL")
    for line in p["instructions"]:
        print(f"  ix: {line}")
    for addr, d in (p.get("sol_delta") or {}).items():
        print(f"  SOL change {addr}: {d:+.9f}")
    if verbose or p["ok"] is False:
        for line in (p.get("logs") or [])[-(200 if verbose else 12):]:
            print(f"    {line}")


def _logged_mints(pubkey: str) -> list[str]:
    """Mints this install launched with `pubkey` as the dev wallet or as the --creator."""
    out = []
    if os.path.exists(config.LAUNCH_LOG):
        with open(config.LAUNCH_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("event") == "launch" and r.get("ok") and pubkey in (r.get("wallet"), r.get("creator")):
                    out.append(r["mint"])
    return out


# ---- wallet ------------------------------------------------------------------------------------------
def cmd_wallet(a) -> int:
    if a.action == "new":
        w = wallets.new(a.label or "")
        print(f"new wallet #{w['id']}: {w['pubkey']}")
        print(f"stored locally in {config.WALLETS_FILE} (git-ignored). Back that file up; nobody else has the key.")
        return 0
    if a.action == "balances":
        return _wallet_balances(a)
    if a.action == "close-empty":
        return _wallet_close_empty(a)
    if a.action == "sweep":
        return _wallet_sweep(a)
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


def _wallet_balances(a) -> int:
    rows = ops.balances(with_fees=not a.no_fees)
    if not rows:
        print("no wallets yet: python -m launcher wallet new")
        return 0
    if a.json:
        print(json.dumps(rows, indent=1))
        return 0
    tot_sol = tot_fee = tot_rent = 0.0
    for r in rows:
        fee = r.get("claimable_sol")
        print(f"#{r['id']}  {r['pubkey']}  {r['sol']:.6f} SOL"
              + (f" | claimable creator fees {fee:.6f} SOL" if fee is not None else "")
              + (f" | {r['empty_accounts']} empty token account(s) = {r['reclaimable_rent_sol']:.6f} SOL rent" if r["empty_accounts"] else "")
              + (f" | {r['label']}" if r["label"] else ""))
        for t in r["tokens"]:
            if t["amount"]:
                print(f"      {t['ui']:>18,.6f}  mint {t['mint']}")
        tot_sol += r["sol"]
        tot_fee += fee or 0
        tot_rent += r["reclaimable_rent_sol"]
    print(f"total: {tot_sol:.6f} SOL in {len(rows)} wallet(s)"
          + ("" if a.no_fees else f" | {tot_fee:.6f} SOL claimable creator fees (SOL pairs; coins launched here)")
          + f" | {tot_rent:.6f} SOL reclaimable rent")
    return 0


def _wallet_close_empty(a) -> int:
    targets = [_wallet(a.wallet)] if a.wallet is not None else wallets.rows()
    if a.owner:
        targets = [{"id": None, "pubkey": a.owner}]
    todo = []
    for w in targets:
        for ixs, labels, detail in ops.close_empty_plan(w["pubkey"]):
            p = ops.plan(w["pubkey"], ixs, labels, cu_limit=200_000)
            print(f"wallet {'#' + str(w['id']) if w['id'] else w['pubkey']}: {len(detail['closed'])} empty account(s), "
                  f"{detail['rent_sol']:.6f} SOL rent")
            _print_plan(p, a.verbose)
            todo.append((w, ixs, labels, detail, p))
    if not todo:
        print("no empty token accounts")
        return 0
    if not a.send:
        print("\nDRY RUN: nothing was sent. Add --send to close them.")
        return 0 if all(x[4]["ok"] for x in todo) else 1
    if a.owner or any(not x[4]["ok"] for x in todo):
        print("\nNot sending: every simulation must pass, and --owner is simulation-only.", file=sys.stderr)
        return 1
    if not _confirm("CLOSE", f"close {sum(len(x[3]['closed']) for x in todo)} empty token account(s)"):
        print("Not confirmed. Nothing was sent.")
        return 1
    rc = 0
    for w, ixs, labels, detail, _ in todo:
        out = ops.execute(w["id"], ixs, labels, "close-empty", detail, cu_limit=200_000)
        print(f"wallet #{w['id']}: {'OK' if out['ok'] else 'FAILED ' + str(out['error'])} {out['solscan']}")
        rc |= 0 if out["ok"] else 1
    return rc


def _wallet_sweep(a) -> int:
    if not a.to:
        print("sweep needs --to <address>: the destination is always typed by you, never guessed", file=sys.stderr)
        return 2
    if a.owner:
        src = {"id": None, "pubkey": a.owner}
    elif a.wallet is not None:
        src = _wallet(a.wallet)
    else:
        print("sweep needs --wallet <id>", file=sys.stderr)
        return 2
    dest = ops.check_destination(a.to, [src["pubkey"]])
    local = {r["pubkey"] for r in wallets.rows()}
    steps = ops.sweep_plan(src["pubkey"], dest, sol=not a.no_sol, tokens=a.tokens, mints=a.mint or None,
                           priority_sol=a.priority, keep_lamports=int(a.keep * 1e9))
    print(f"sweep {src['pubkey']} -> {dest}" + (" (one of your local wallets)" if dest in local else " (NOT a local wallet)"))
    sims = []
    for ixs, labels, detail in steps:
        if not ixs:
            print(f"  later: {labels[0]} (sized from the live balance once the token transfers land)")
            sims.append(None)
            continue
        p = ops.plan(src["pubkey"], ixs, labels, a.priority, cu_limit=300_000, watch=[dest])
        _print_plan(p, a.verbose)
        sims.append(p)
    if not a.send:
        print("\nDRY RUN: nothing was sent. Add --send to sweep.")
        return 0 if all(p is None or p["ok"] for p in sims) else 1
    if a.owner or any(p is not None and not p["ok"] for p in sims):
        print("\nNot sending: every simulation must pass, and --owner is simulation-only.", file=sys.stderr)
        return 1
    print(f"\nThis sends REAL transaction(s) on {config.rpc_label()} RPC from wallet #{src['id']} to {dest}.")
    print("It cannot be undone. Check the destination character by character.")
    if input("Type the full destination address again to confirm: ").strip() != dest:
        print("Not confirmed. Nothing was sent.")
        return 1
    for ixs, labels, detail in steps:
        if detail["kind"] == "sol":
            ixs, labels, detail = ops.sol_sweep_now(src["pubkey"], dest, a.priority, int(a.keep * 1e9))
        out = ops.execute(src["id"], ixs, labels, "sweep", detail, a.priority, cu_limit=300_000)
        print(f"{detail['kind']}: {'OK' if out['ok'] else 'FAILED ' + str(out['error'])} {out['solscan']}")
        if not out["ok"]:
            return 1
    return 0


# ---- quotes ------------------------------------------------------------------------------------------
def cmd_quotes(a) -> int:
    if a.check:
        q = quotes.resolve(a.check, T.rpc, T.global_state())
        print(json.dumps(q.public(), indent=1) if a.json else
              f"{q.symbol}  {q.mint}\n  source: {q.source} | decimals {q.decimals} | token program {q.token_program}\n"
              f"  a coin paired with it has depth {q.depth}"
              + (f" | starting quote reserves {q.ui(q.initial_virtual_quote_reserves):,.6f} {q.symbol}"
                 if q.initial_virtual_quote_reserves else "")
              + "".join(f"\n  - {n}" for n in q.notes))
        return 0
    if a.refresh:
        snap = quotes.build_snapshot(T.rpc, T.global_state())
        path = a.out or quotes.SNAPSHOT
        with open(path, "w", encoding="utf-8") as f:
            json.dump(snap, f, indent=0, ensure_ascii=False)
        print(f"wrote {len(snap['mints'])} listed quote mints to {path}")
        return 0
    snap = quotes.snapshot()
    rows = snap["mints"]
    if a.live:
        live = quotes.listed(T.rpc, T.global_state(), ttl=0)
        known = {r["mint"] for r in rows}
        rows = [r for r in rows if r["mint"] in live] + [
            {"mint": m, "symbol": "?", "decimals": None, "source": v["source"]} for m, v in live.items() if m not in known]
    if a.json:
        print(json.dumps({"taken_at": snap.get("taken_at"), "mints": rows}, indent=1))
        return 0
    print("SOL        (default)  So11111111111111111111111111111111111111112")
    for r in rows:
        print(f"{r['symbol']:<10} {r['source']:<9}  {r['mint']}")
    print(f"\n{len(rows)} mints listed by pump.fun ({'checked live' if a.live else 'bundled snapshot; --live re-checks the chain'}).")
    print("Any other pump.fun coin that is not in mayhem mode can also be the pair: pass its mint to --quote.")
    print("Symbols are whatever each mint's own metadata says. The mint address is the identity.")
    return 0


# ---- create ------------------------------------------------------------------------------------------
def _variant(a) -> dict:
    return {"name": a.name, "ticker": a.ticker, "description": a.description or "", "twitter": a.twitter or "",
            "telegram": a.telegram or "", "website": a.website or ""}


def _opts(a) -> dict:
    return {"quote": a.quote, "creator": a.creator, "mayhem": a.mayhem, "cashback": a.cashback,
            "creator_fee_bps": a.creator_fee_bps, "holder_reward": a.holder_rewards}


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
        res = create.build_offline(v, uri=a.uri, priority_sol=a.priority, cu_limit=a.cu_limit, opts=_opts(a))
        _print_info(res["info"], a.verbose)
        print("\nNothing was signed or sent.")
        return 0

    uri = a.uri
    user = None
    if a.wallet is not None:
        user = _wallet(a.wallet)["pubkey"]

    if not a.send:
        # ---- DRY RUN: no private key is read, nothing is signed with a real key, nothing is sent ----
        notes = []
        if not user:
            user = str(Keypair().pubkey())
            notes.append("no --wallet given: simulated with a throwaway public key")
        if not uri:
            uri = create.PLACEHOLDER_URI
            notes.append("no --uri given: simulated with a placeholder metadataUri")
        res = create.build_and_simulate(v, user, Keypair(), uri, a.dev_buy, a.priority, a.cu_limit, opts=_opts(a))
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
    res = create.build_and_simulate(v, user, Keypair(), uri, a.dev_buy, a.priority, a.cu_limit, opts=_opts(a))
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
                        allow_reuse=a.allow_reuse, opts=_opts(a))
    if out["ok"]:
        print(f"LAUNCHED {out['mint']}\n{out['pump_url']}\n{out['solscan']}")
        return 0
    print(f"send failed: {out['error']} (sig {out['sig']})", file=sys.stderr)
    return 1


# ---- fees --------------------------------------------------------------------------------------------
def _fee_quote(spec: str | None) -> quotes.Quote:
    if not spec or spec.upper() in ("SOL", "WSOL"):
        return quotes.SOL
    mint = spec if (T.s.is_valid_pubkey(spec) and len(spec) >= 32) else quotes.symbol_to_mint(spec)
    return F.quote_for(T.rpc, mint)


def _sim_payer(w: dict | None) -> tuple[str, bool]:
    """Payer for a dry run of a permissionless instruction: the local wallet, else a funded stand-in."""
    if w:
        return w["pubkey"], False
    return create.proxy_payer(10_000_000), True


def _print_status(st: dict) -> None:
    d = st["decimals"]
    print(f"creator {st['creator']} | {st['quote']}: {st['total']:.6f} claimable"
          + (" | THIS IS A FEE-SHARING CONFIG (use `fees distribute`)" if st["is_sharing_config"] else ""))
    print(f"   pump vault {st['vault_units'] / 10 ** d:.6f} | PumpSwap vault {st['amm_units'] / 10 ** d:.6f} | "
          f"still on curves {st['unswept_curve'] / 10 ** d:.6f} | still on pools {st['unswept_pool'] / 10 ** d:.6f}")
    if st["deposit"]:
        print(f"   a claim first pays a one-time {st['deposit'] / 10 ** d:.6f} SOL deposit to open the pump vault"
              + (": CLAIMING NOW COSTS MORE THAN IT PAYS" if st["total_units"] <= st["deposit"] else ""))
    for c in st["coins"]:
        if c.get("error"):
            print(f"   coin {c['mint']}: {c['error']}")
        elif not c["counts"]:
            print(f"   coin {c['mint']}: not counted (its creator is {c['creator']}"
                  + (", a fee-sharing config" if c["sharing_config"] else "")
                  + (", holder rewards" if c["holder_reward"] else "") + ")")


def cmd_fees(a) -> int:
    act = a.action
    w = _wallet(a.wallet) if a.wallet is not None else None
    if act == "status":
        q = _fee_quote(a.quote)
        targets = [a.creator] if a.creator else ([w["pubkey"]] if w else [r["pubkey"] for r in wallets.rows()])
        if not targets:
            print("no local wallets; pass --creator <address>")
            return 0
        for c in targets:
            _print_status(F.status(T.rpc, c, q, (a.mint or []) + _logged_mints(c)))
        print("\nCoins traded with pump's v3 instructions keep the fee on the curve until it is swept: pass "
              "--mint <mint> for coins not launched from this install so that part is counted.")
        return 0

    if act in ("claim", "claim-all"):
        q = _fee_quote(a.quote)
        if act == "claim":
            creator = a.creator or (w["pubkey"] if w else None)
            if not creator:
                print("claim needs --wallet <id> (claims for that wallet) or --creator <address>", file=sys.stderr)
                return 2
            jobs = [(creator, w)]
        else:
            jobs = [(r["pubkey"], r) for r in wallets.rows()]
        todo = []
        for creator, payer_w in jobs:
            st = F.status(T.rpc, creator, q, (a.mint or []) + _logged_mints(creator))
            if act == "claim-all" and st["total"] < a.min:
                continue
            _print_status(st)
            payer, proxied = _sim_payer(payer_w)
            ixs, labels = F.claim_plan(st, payer, q)
            p = ops.plan(payer, ixs, labels, a.priority, watch=[creator])
            _print_plan(p, a.verbose)
            if proxied and not p.get("nothing"):
                print("  ! no --wallet given: simulated with a stand-in fee payer (the claim itself is permissionless)")
            if not p.get("nothing"):
                todo.append((creator, payer_w, ixs, labels, p, st))
        if not todo:
            print("nothing to claim")
            return 0
        if not a.send:
            print("\nDRY RUN: nothing was sent. Add --send to claim.")
            return 0 if all(x[4]["ok"] for x in todo) else 1
        if any(x[1] is None or not x[4]["ok"] for x in todo):
            print("\nNot sending: --send needs --wallet <id> as the fee payer and a passing simulation.", file=sys.stderr)
            return 1
        total = sum(x[5]["total"] for x in todo)
        deposit = sum(x[5]["deposit"] for x in todo) / 1e9
        if not _confirm("CLAIM", f"claim about {total:.6f} {q.symbol} of creator fees in {len(todo)} transaction(s)"
                                 + (f", minus {deposit:.6f} SOL of one-time vault deposits" if deposit else "") + "; "
                                 "fees are paid to each coin's recorded creator"):
            print("Not confirmed. Nothing was sent.")
            return 1
        rc = 0
        for creator, payer_w, ixs, labels, _, st in todo:
            out = ops.execute(payer_w["id"], ixs, labels, "claim", {"creator": creator, "quote": q.symbol,
                                                                    "expected": st["total"]}, a.priority)
            print(f"{creator}: {'OK' if out['ok'] else 'FAILED ' + str(out['error'])} {out['solscan']}")
            rc |= 0 if out["ok"] else 1
        return rc

    if act == "claim-cashback":
        q = _fee_quote(a.quote)
        user = a.creator or (w["pubkey"] if w else None)
        if not user:
            print("claim-cashback needs --wallet <id> or --creator <address> (the trader who earned it)", file=sys.stderr)
            return 2
        payer, proxied = _sim_payer(w)
        ixs = [F.claim_cashback_v2_ix(user, q)]
        labels = [f"pump.claim_cashback_v2 ({q.symbol}) -> {user}"]
        if not q.is_sol:
            ixs.insert(0, F.ata_idempotent_ix(payer, user, q.mint, q.token_program))
            labels.insert(0, f"AssociatedToken.CreateIdempotent ({q.symbol} account of the trader)")
        p = ops.plan(payer, ixs, labels, a.priority, watch=[user])
        _print_plan(p, a.verbose)
        print("  cashback is deprecated: only trades on cashback coins created before pump.fun retired it accrue any.")
        return _send_one(a, w, ixs, labels, p, "claim-cashback", "CLAIM", f"claim cashback for {user}", {"user": user})

    if not a.mint or len(a.mint) != 1:
        print(f"fees {act} needs exactly one --mint <mint>", file=sys.stderr)
        return 2
    mint = a.mint[0]
    if act == "share":
        shares = F.parse_shares(a.share or [])
        ci = F.coin_info(T.rpc, mint)
        signer = w["pubkey"] if w else ((ci["sharing_config"] or {}).get("admin") or ci["creator"])
        ixs, labels, ci = F.share_plan(T.rpc, signer, mint, shares)
        p = ops.plan(signer, ixs, labels, a.priority, cu_limit=500_000)
        print(f"coin {mint} | creator {ci['creator']} | fee sharing: {'exists' if ci['sharing_config'] else 'none yet'}")
        _print_plan(p, a.verbose)
        print("  ! the split is FINAL: pump.fun allows update_fee_shares once per coin, then the admin is revoked.")
        if not w:
            print("  ! no --wallet given: simulated as the coin's creator. Only the creator's own wallet can send this.")
        return _send_one(a, w, ixs, labels, p, "fee-share", "FINAL", f"set the FINAL creator-fee split of {mint}",
                         {"mint": mint, "shares": shares}, cu_limit=500_000)
    if act == "distribute":
        payer, proxied = _sim_payer(w)
        ixs, labels, ci = F.distribute_plan(T.rpc, payer, mint)
        holders = [x for x, _ in ci["sharing_config"]["shareholders"]]
        p = ops.plan(payer, ixs, labels, a.priority, watch=holders[:6])
        _print_plan(p, a.verbose)
        return _send_one(a, w, ixs, labels, p, "fee-distribute", "CLAIM", f"distribute the creator fees of {mint} "
                         "to its shareholders", {"mint": mint})
    return 2


def _send_one(a, w, ixs, labels, p, event: str, word: str, what: str, detail: dict, cu_limit: int = 400_000) -> int:
    if p.get("nothing"):
        return 0
    if not a.send:
        print("\nDRY RUN: nothing was sent. Add --send (with --wallet) to do it.")
        return 0 if p["ok"] else 1
    if w is None or not p["ok"] or p["payer"] != w["pubkey"]:
        print("\nNot sending: --send needs --wallet <id> and a passing simulation with that wallet as payer.", file=sys.stderr)
        return 1
    if not _confirm(word, what):
        print("Not confirmed. Nothing was sent.")
        return 1
    out = ops.execute(w["id"], ixs, labels, event, detail, a.priority, cu_limit)
    print(f"{'OK' if out['ok'] else 'FAILED ' + str(out['error'])} {out['solscan']}")
    return 0 if out["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m launcher", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("wallet", help="local dev wallets: new, list, balances, close-empty, sweep")
    w.add_argument("action", choices=["new", "list", "balances", "close-empty", "sweep"])
    w.add_argument("--label", default="")
    w.add_argument("--wallet", type=int, help="local wallet id (close-empty: default all; sweep: required)")
    w.add_argument("--to", help="sweep: destination address. Always typed by you; there is no default")
    w.add_argument("--tokens", action="store_true", help="sweep: also move every token balance (and close the emptied accounts)")
    w.add_argument("--mint", action="append", help="sweep --tokens: only this mint (repeatable)")
    w.add_argument("--no-sol", action="store_true", help="sweep: leave the SOL where it is")
    w.add_argument("--keep", type=float, default=0.0, help="sweep: SOL to leave behind (default 0)")
    w.add_argument("--priority", type=float, default=ops.DEFAULT_PRIORITY_SOL, help="priority fee per transaction, SOL")
    w.add_argument("--owner", help="simulation only: run close-empty / sweep against any public address")
    w.add_argument("--no-fees", action="store_true", help="balances: skip the claimable creator fee lookup")
    w.add_argument("--json", action="store_true")
    w.add_argument("--send", action="store_true", help="really send (asks for a typed confirmation)")
    w.add_argument("-v", "--verbose", action="store_true")
    w.set_defaults(fn=cmd_wallet)

    qp = sub.add_parser("quotes", help="assets a coin can be paired with")
    qp.add_argument("--check", metavar="MINT|SYMBOL", help="resolve one pair against the chain and explain it")
    qp.add_argument("--live", action="store_true", help="re-read the listed mints from chain")
    qp.add_argument("--refresh", action="store_true", help="rebuild the bundled symbol snapshot from chain")
    qp.add_argument("--out", help="--refresh: write here instead of the bundled file")
    qp.add_argument("--json", action="store_true")
    qp.set_defaults(fn=cmd_quotes)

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
    c.add_argument("--quote", default="SOL", metavar="MINT|SYMBOL",
                   help="the pair. SOL (default), USDC, a symbol from `python -m launcher quotes`, or the mint of any "
                        "pump.fun coin that is not in mayhem mode. Not changeable after the create")
    c.add_argument("--dev-buy", type=float, default=0.0,
                   help="amount the dev wallet buys in the same tx, in the PAIR's asset: SOL for a SOL pair, quote "
                        "tokens otherwise (the wallet must already hold them; nothing is swapped for you). Default 0")
    c.add_argument("--creator", metavar="ADDRESS",
                   help="address recorded as the coin's creator = where its creator fees go (default: the dev wallet). "
                        "Use a separate fee wallet, e.g. one run by a fee-mode keeper. Claims always pay this address")
    c.add_argument("--creator-fee-bps", type=int, default=0,
                   help="creator fee rate in basis points, custom pairs only (not SOL or USDC, where pump.fun ignores "
                        "it). 0 = pump.fun's standard schedule; the on-chain maximum is read at build time")
    c.add_argument("--holder-rewards", action="store_true",
                   help="holder-rewards coin: the creator fee of every trade is set aside for holders and pump.fun "
                        "pays it out. Nothing for the creator to claim. PERMANENT")
    c.add_argument("--mayhem", action="store_true",
                   help="mayhem mode: pump.fun's agent gets extra supply and trades the coin for its first 24h. SOL "
                        "and USDC pairs only. Cannot be turned off afterwards")
    c.add_argument("--cashback", action="store_true",
                   help="DEPRECATED by pump.fun: create_v2 rejects it (CashbackDeprecated). Kept so the simulation "
                        "shows the refusal")
    c.add_argument("--priority", type=float, default=create.DEFAULT_PRIORITY_SOL, help="priority fee, SOL total")
    c.add_argument("--cu-limit", type=int, default=None,
                   help=f"compute unit limit (default {create.DEFAULT_CU_LIMIT} for SOL pairs, "
                        f"{create.DEFAULT_CU_LIMIT_QUOTE} otherwise)")
    c.add_argument("--dry-run", action="store_true", help="build + simulate, never send (this is the default)")
    c.add_argument("--offline", action="store_true", help="build only: no network, no simulation, no dev buy, SOL pair")
    c.add_argument("--send", action="store_true", help="really launch (asks you to type the ticker)")
    c.add_argument("--no-vanity", action="store_true", help="use a random mint instead of the vanity pool")
    c.add_argument("--allow-reuse", action="store_true", help="allow a wallet that already launched from this install")
    c.add_argument("-v", "--verbose", action="store_true", help="print all simulation logs")
    c.set_defaults(fn=cmd_create)

    f = sub.add_parser("fees", help="creator fees: status, claim, claim-all, claim-cashback, share, distribute",
                       description="Creator fee tools. Everything is a dry run unless --send is given. Claims are "
                                   "permissionless on-chain and always pay the coin's recorded creator.")
    f.add_argument("action", choices=["status", "claim", "claim-all", "claim-cashback", "share", "distribute"])
    f.add_argument("--wallet", type=int, help="local wallet id: the creator to claim for, and the fee payer")
    f.add_argument("--creator", metavar="ADDRESS", help="claim for / look at this creator instead (e.g. a fee wallet)")
    f.add_argument("--quote", default="SOL", metavar="MINT|SYMBOL", help="fee asset: SOL (default) or the pair's quote")
    f.add_argument("--mint", action="append", help="coin mint (repeatable): sweep fees still on its curve / pool; "
                                                   "required for share and distribute")
    f.add_argument("--share", action="append", metavar="ADDRESS:BPS",
                   help="share: one shareholder (repeatable, max 10). 2500 = 25%%, or write 25%%. Must total 100%%")
    f.add_argument("--min", type=float, default=0.001, help="claim-all: skip wallets with less than this claimable")
    f.add_argument("--priority", type=float, default=ops.DEFAULT_PRIORITY_SOL, help="priority fee per transaction, SOL")
    f.add_argument("--send", action="store_true", help="really send (asks for a typed confirmation)")
    f.add_argument("-v", "--verbose", action="store_true")
    f.set_defaults(fn=cmd_fees)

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
