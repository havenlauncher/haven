"""Local UI: narrative/post -> prefilled coin -> Simulate -> one explicit Launch click.

  python -m web                 # http://127.0.0.1:8860
  python -m web --grind 3       # also pre-grind 3 vanity "...pump" mints in the background

Safety model:
  - binds to 127.0.0.1 only; there is no remote mode;
  - one coin per request, one dev wallet, optional dev buy in the SAME transaction; no other
    wallets, no bundles, no follow-up buys;
  - /launch and /wallets/new need the per-process page token and a same-origin request; /launch
    also needs confirm:"LAUNCH" in the body and a passing pre-send simulation; one launch at a time;
  - /tools/* (claim creator fees, close empty token accounts, sweep) simulate by default; they send
    only with the page token, a same-origin request and a typed confirmation in the body ("CLAIM",
    "CLOSE", or for a sweep the full destination address typed a second time);
  - private keys are read from the local wallet file only inside the confirmed launch path and are
    never logged, printed or returned by any endpoint;
  - the Feed panel reads the local feeds endpoint (feeds/server.py, loopback, its own origin check).
    It is started with the page only when a feed source is configured. "Launch from post" only
    prefills a variant: the upload, the simulation and the typed LAUNCH are the same as by hand.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets as pysecrets
import threading
import time
from types import SimpleNamespace

import feeds
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from solders.keypair import Keypair

from launcher import config, create, grind, meta, ops, quotes, suggest, wallets
from launcher import feetools as F
from launcher import pumptx as T
from radar import samepost

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = config.PORT
TOKEN = pysecrets.token_urlsafe(24)  # injected into the page; required by the state-changing routes
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
DEFAULTS = {"dev_buy_sol": 0.0, "priority_sol": create.DEFAULT_PRIORITY_SOL, "cu_limit": create.DEFAULT_CU_LIMIT,
            "autosell": {"enabled": False, "delay": 2.0, "slippage": 30, "cu_price": 1_000_000, "dry": True}}
_launch_lock = threading.Lock()
_hist: dict = {}

app = FastAPI(title=config.PROJECT_NAME, docs_url=None, redoc_url=None, openapi_url=None)


def err(e: Exception, code: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=code)


def _from_page(req: Request) -> bool:
    return req.headers.get("origin") in ALLOWED_ORIGINS and req.headers.get("x-launch-token") == TOKEN


def _num(body: dict, k: str, default):
    x = body.get(k)
    return default if x in (None, "") else type(default)(x)


def _cu(body: dict) -> int | None:
    """The page's CU limit applies to SOL pairs; other pairs use the larger built-in default unless raised."""
    cu = _num(body, "cu_limit", DEFAULTS["cu_limit"])
    q = str((body.get("options") or {}).get("quote") or "SOL").upper()
    return cu if q in ("", "SOL", "WSOL") else max(cu, create.DEFAULT_CU_LIMIT_QUOTE)


# ---- wallets (public keys only, ever) ----------------------------------------------------------
def wallet_view(history: bool) -> list[dict]:
    rows = wallets.rows()
    if not rows:
        return []
    pubs = [r["pubkey"] for r in rows]
    vals = T.rpc.call("getMultipleAccounts", [pubs, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}])["value"]
    done = create.launched_wallets()
    for r, v in zip(rows, vals):
        r["sol"] = round(((v or {}).get("lamports") or 0) / 1e9, 6)
        r["launched_here"] = done.get(r["pubkey"], {}).get("mint")
        if history:
            h = _hist.get(r["pubkey"])
            if h is None or time.time() - h[1] > 120:
                try:
                    n = len(T.rpc.call("getSignaturesForAddress", [r["pubkey"], {"limit": 25}]) or [])
                except Exception:  # noqa: BLE001
                    n = None
                _hist[r["pubkey"]] = (n, time.time())
            r["tx_count"] = _hist[r["pubkey"]][0]
    return rows


# ---- feeds: the local feed endpoint runs next to the page when a source is configured -------------
FEED: dict = {"server": None, "runner": None, "settings": None, "watchlist": None, "error": ""}
_feed_lock = threading.Lock()


def feed_sources(settings, watchlist) -> list[str]:
    """Feed sources the user has set up: credentials in .env, RSS feeds in the watchlist, or a webhook secret."""
    out = []
    if settings.x_bearer_token:
        out.append("x")
    if settings.telegram_bot_token:
        out.append("telegram")
    if settings.telegram_api_id and settings.telegram_api_hash:
        out.append("telegram_user")
    if watchlist.section("rss").get("feeds"):
        out.append("rss")
    if settings.webhook_secret:
        out.append("webhook")
    return out


def start_feeds(force: bool = False) -> dict:
    """Start the feed hub, its sources and the local endpoint. Without `force` this does nothing
    unless a source is configured, so a plain install opens no second port."""
    with _feed_lock:
        if FEED["server"] is None:
            FEED["error"] = ""
            try:
                hub, runner, watchlist, settings = feeds.create()
                FEED.update(settings=settings, watchlist=watchlist)
                if force or feed_sources(settings, watchlist):
                    server = feeds.FeedServer(hub, settings, watchlist, runner, same_post=samepost.lookup)
                    runner.start()
                    server.start()
                    FEED.update(server=server, runner=runner)
            except Exception as e:  # noqa: BLE001  a bad watchlist or a busy port must not stop the launcher
                FEED["error"] = config.redact(f"{type(e).__name__}: {e}", FEED["settings"].secrets() if FEED["settings"] else [])
    return feed_view()


def stop_feeds() -> None:
    with _feed_lock:
        if FEED["server"] is not None:
            FEED["runner"].stop()
            FEED["server"].stop()
        FEED.update(server=None, runner=None)


def feed_view() -> dict:
    """What the page needs to find the feed endpoint. No credential values."""
    st, wl, srv = FEED["settings"], FEED["watchlist"], FEED["server"]
    return {"running": srv is not None, "port": srv.port if srv else None,
            "configured": feed_sources(st, wl) if st and wl else [],
            "watchlist_path": st.watchlist_path if st else "", "error": FEED["error"]}


# ---- routes ------------------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(HERE, "index.html"), encoding="utf-8") as f:
        html = f.read()
    html = html.replace("__LAUNCH_TOKEN__", TOKEN).replace("__APP_NAME__", config.PROJECT_NAME)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/config")
def get_config():
    return {"project": config.PROJECT_NAME, "defaults": DEFAULTS, "max_dev_buy": config.MAX_DEV_BUY,
            "model_names": bool(os.environ.get("ANTHROPIC_API_KEY")), "model": suggest.MODEL,
            "pinata": meta.have_pinata(), "grind": grind.status(), "rpc": config.rpc_label(),
            "fee_hook": T.fees.settings()["enabled"], "block0_notice": create.BLOCK0_NOTICE,
            "feeds": feed_view(),
            "pairs": [{"symbol": "SOL", "mint": T.s.WSOL, "source": "sol"}] + [
                {"symbol": r["symbol"], "mint": r["mint"], "source": r["source"]} for r in quotes.snapshot()["mints"]]}


@app.post("/feeds/start")
async def feeds_start(req: Request):
    """The "start the feed" button of the empty state: open the local feed endpoint with no source yet."""
    if not _from_page(req):
        return JSONResponse({"ok": False, "error": "only accepted from the local page"}, status_code=403)
    view = start_feeds(force=True)
    return JSONResponse({"ok": view["running"], "feeds": view, "error": view["error"]},
                        status_code=200 if view["running"] else 500)


@app.post("/quote/check")
async def quote_check(req: Request):
    """Resolve a pair (symbol or mint) against the chain. Read-only."""
    b = await req.json()
    try:
        return {"ok": True, "pair": quotes.resolve(str(b.get("quote") or ""), T.rpc, T.global_state()).public()}
    except Exception as e:  # noqa: BLE001
        return err(e)


@app.get("/wallets")
def get_wallets(history: int = 0):
    try:
        return {"ok": True, "wallets": wallet_view(bool(history))}
    except Exception as e:  # noqa: BLE001
        return err(e, 500)


@app.post("/wallets/new")
async def new_wallet(req: Request):
    if not _from_page(req):
        return JSONResponse({"ok": False, "error": "only accepted from the local page"}, status_code=403)
    b = await req.json()
    return {"ok": True, "wallet": wallets.new(str(b.get("label") or ""))}


@app.post("/prepare")
async def prepare(req: Request):
    b = await req.json()
    try:
        return {"ok": True, **suggest.prepare(b.get("tweet_url"), b.get("text"), b.get("images") or [])}
    except Exception as e:  # noqa: BLE001
        return err(e)


@app.post("/metadata")
async def metadata(req: Request):
    b = await req.json()
    try:
        v, _ = create.validate(b.get("variant"))
        return {"ok": True, **meta.upload(v, b.get("provider"))}
    except Exception as e:  # noqa: BLE001
        return err(e)


@app.post("/simulate")
async def simulate(req: Request):
    """Dry run: builds the full transaction and calls simulateTransaction. Nothing is sent."""
    b = await req.json()
    try:
        wid = int(b["wallet_index"])
        w = next((r for r in wallets.rows() if r["id"] == wid), None)
        if not w:
            raise ValueError("unknown wallet")
        uri = (b.get("variant") or {}).get("metadata_uri") or create.PLACEHOLDER_URI
        res = create.build_and_simulate(b.get("variant"), w["pubkey"], Keypair(), uri,
                                        _num(b, "dev_buy_sol", DEFAULTS["dev_buy_sol"]),
                                        _num(b, "priority_sol", DEFAULTS["priority_sol"]),
                                        _cu(b), opts=b.get("options") or {})
        info = res["info"]
        n = grind.count()
        info["mint_note"] = (f"sim used a throwaway mint; launch uses a vanity …{grind.SUFFIX} mint from the pool ({n} ready)"
                             if n else "sim used a throwaway mint; pool empty so launch uses a random mint")
        if not (b.get("variant") or {}).get("metadata_uri"):
            info["warnings"].append("no metadataUri yet: simulated with a placeholder URI (upload or paste one before launch)")
        return {"ok": True, "sim": info}
    except Exception as e:  # noqa: BLE001
        return err(e)


def _autosell(user_kp: Keypair, mint: str, cfg: dict, row: dict) -> None:
    """Optional, off by default: sell this one wallet's own bag of this one mint after `delay` seconds."""
    try:
        from autosell import core as autosell  # noqa: PLC0415
        if not autosell.BUYBACK:
            autosell.load_buyback()
        time.sleep(max(0.0, float(cfg.get("delay", 2.0))))
        a = SimpleNamespace(slippage=float(cfg.get("slippage", 30)), cu_price=int(cfg.get("cu_price", 1_000_000)))
        res = autosell.do_sell(str(user_kp.pubkey()), user_kp, mint, T.TOKEN22, a, live=not cfg.get("dry"))
        res.update(symbol=row.get("ticker"), name=row.get("name"), delay=cfg.get("delay"),
                   mode="dry" if cfg.get("dry") else "live", source="web")
        autosell.record(res)
        create.record({"t": time.time(), "event": "autosell", "mint": mint, "wallet": str(user_kp.pubkey()),
                       "result": res.get("result"), "sig": res.get("sig"), "expected": res.get("expected")})
    except Exception as e:  # noqa: BLE001
        create.record({"t": time.time(), "event": "autosell", "mint": mint, "result": "error", "error": type(e).__name__})


@app.post("/launch")
async def launch(req: Request):
    if not _from_page(req):
        return JSONResponse({"ok": False, "error": "launch is only accepted from the local page button"}, status_code=403)
    b = await req.json()
    if b.get("confirm") != "LAUNCH":
        return JSONResponse({"ok": False, "error": 'missing confirm:"LAUNCH"'}, status_code=400)
    if not _launch_lock.acquire(blocking=False):
        return JSONResponse({"ok": False, "error": "another launch is in flight"}, status_code=409)
    try:
        v_in = b.get("variant") or {}
        v, _ = create.validate(v_in)
        uri = v_in.get("metadata_uri") or meta.upload(v, b.get("provider"))["metadataUri"]
        auto = {**DEFAULTS["autosell"], **(b.get("autosell") or {})}
        on_ok = None
        pair = str((b.get("options") or {}).get("quote") or "SOL").upper()
        if auto.get("enabled") and pair not in ("", "SOL", "WSOL"):
            raise ValueError("autosell only supports SOL pairs: switch it off for this launch")
        if auto.get("enabled"):
            def on_ok(user_kp, row):
                threading.Thread(target=_autosell, args=(user_kp, row["mint"], auto, row), daemon=True).start()
        out = create.launch(v, int(b["wallet_index"]), uri, _num(b, "dev_buy_sol", DEFAULTS["dev_buy_sol"]),
                            _num(b, "priority_sol", DEFAULTS["priority_sol"]), _cu(b),
                            use_vanity=bool(b.get("use_vanity", True)), allow_reuse=bool(b.get("allow_reuse")),
                            on_success=on_ok, opts=b.get("options") or {})
        if not out["ok"]:
            return JSONResponse({"ok": False, "error": T.outcome(False, out["error"]), "unconfirmed": T.is_unconfirmed(out["error"]), "sig": out["sig"]}, status_code=502)
        return {"ok": True, "sig": out["sig"], "mint": out["mint"], "vanity": out["vanity"], "pump_url": out["pump_url"],
                "solscan": out["solscan"], "autosell": auto if auto.get("enabled") else None}
    except Exception as e:  # noqa: BLE001
        return err(e)
    finally:
        _launch_lock.release()


@app.get("/launches")
def launches():
    rows = []
    if os.path.exists(config.LAUNCH_LOG):
        with open(config.LAUNCH_LOG, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
    return {"ok": True, "rows": rows[-50:]}


# ---- tools: creator fees + wallet ops. Dry run unless confirmed from the page ---------------------
def _wallet_row(wid) -> dict:
    w = next((r for r in wallets.rows() if r["id"] == int(wid)), None)
    if not w:
        raise ValueError("unknown wallet")
    return w


def _launched_mints(pub: str) -> list[str]:
    out = []
    if os.path.exists(config.LAUNCH_LOG):
        with open(config.LAUNCH_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("event") == "launch" and r.get("ok") and pub in (r.get("wallet"), r.get("creator")):
                    out.append(r["mint"])
    return out


@app.get("/tools/balances")
def tools_balances(fees: int = 1):
    try:
        return {"ok": True, "wallets": ops.balances(with_fees=bool(fees))}
    except Exception as e:  # noqa: BLE001
        return err(e, 500)


def _run_steps(req: Request, b: dict, w: dict, steps: list, event: str, confirm: str, cu_limit: int):
    """Simulate every step. Send only if the body carries the typed confirmation and the page token."""
    if b.get("confirm") and b.get("confirm") != confirm:
        return JSONResponse({"ok": False, "error": "confirmation text does not match"}, status_code=400)
    sims = [ops.public(ops.plan(w["pubkey"], ixs, labels, cu_limit=cu_limit)) if ixs
            else {"ok": None, "later": True, "instructions": labels} for ixs, labels, _ in steps]
    if not b.get("confirm"):
        return {"ok": True, "dry": True, "steps": sims}
    if any(s.get("ok") is False for s in sims):
        return JSONResponse({"ok": False, "error": "a simulation failed; nothing was sent", "steps": sims}, status_code=400)
    if not _launch_lock.acquire(blocking=False):
        return JSONResponse({"ok": False, "error": "another send is in flight"}, status_code=409)
    try:
        sent = []
        for ixs, labels, detail in steps:
            if detail.get("kind") == "sol" and not ixs:
                ixs, labels, detail = ops.sol_sweep_now(w["pubkey"], detail["dest"], keep_lamports=detail.get("keep_lamports", 0))
            out = ops.execute(w["id"], ixs, labels, event, detail, cu_limit=cu_limit)
            sent.append({"ok": out["ok"], "sig": out["sig"], "solscan": out["solscan"], "error": out["error"]})
            if not out["ok"]:
                break
        return {"ok": all(x["ok"] for x in sent), "sent": sent}
    finally:
        _launch_lock.release()


@app.post("/tools/claim")
async def tools_claim(req: Request):
    """Claim one local wallet's creator fees (SOL pairs + coins launched here). Confirm with "CLAIM"."""
    b = await req.json()
    if b.get("confirm") and not _from_page(req):  # a send request must come from the page itself
        return JSONResponse({"ok": False, "error": "only accepted from the local page"}, status_code=403)
    try:
        w = _wallet_row(b["wallet_index"])
        st = F.status(T.rpc, w["pubkey"], mints=_launched_mints(w["pubkey"]) + list(b.get("mints") or []))
        ixs, labels = F.claim_plan(st, w["pubkey"])
        if not ixs:
            return {"ok": True, "dry": True, "steps": [], "claimable": st["total"]}
        return _run_steps(req, b, w, [(ixs, labels, {"creator": w["pubkey"], "expected": st["total"]})], "claim", "CLAIM", 400_000)
    except Exception as e:  # noqa: BLE001
        return err(e)


@app.post("/tools/close-empty")
async def tools_close_empty(req: Request):
    """Close one local wallet's zero-balance token accounts. Confirm with "CLOSE"."""
    b = await req.json()
    if b.get("confirm") and not _from_page(req):  # a send request must come from the page itself
        return JSONResponse({"ok": False, "error": "only accepted from the local page"}, status_code=403)
    try:
        w = _wallet_row(b["wallet_index"])
        return _run_steps(req, b, w, ops.close_empty_plan(w["pubkey"]), "close-empty", "CLOSE", 200_000)
    except Exception as e:  # noqa: BLE001
        return err(e)


@app.post("/tools/sweep")
async def tools_sweep(req: Request):
    """Sweep one local wallet to the address typed in the page. Confirm by sending that address again."""
    b = await req.json()
    if b.get("confirm") and not _from_page(req):  # a send request must come from the page itself
        return JSONResponse({"ok": False, "error": "only accepted from the local page"}, status_code=403)
    try:
        w = _wallet_row(b["wallet_index"])
        dest = ops.check_destination(str(b.get("to") or ""), [w["pubkey"]])
        steps = ops.sweep_plan(w["pubkey"], dest, sol=bool(b.get("sol", True)), tokens=bool(b.get("tokens")))
        return _run_steps(req, b, w, steps, "sweep", dest, 300_000)
    except Exception as e:  # noqa: BLE001
        return err(e)


@app.get("/grind")
def grind_status():
    return grind.status()


@app.post("/grind")
async def grind_start(req: Request):
    b = await req.json()
    return grind.stop() if b.get("stop") else grind.start(int(b.get("n", 3)))


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m web", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--grind", type=int, default=0, help="pre-grind N vanity mints in the background")
    ap.add_argument("--no-feeds", action="store_true", help="do not start the feed endpoint")
    a = ap.parse_args()
    if a.grind:
        grind.start(a.grind)
    fv = feed_view() if a.no_feeds else start_feeds()
    print(f"{config.PROJECT_NAME} on http://127.0.0.1:{PORT}  (rpc: {config.rpc_label()}, "
          f"names: {'model' if os.environ.get('ANTHROPIC_API_KEY') else 'heuristic'}, "
          f"pinata: {'on' if meta.have_pinata() else 'off'}, fee hook: {'ON' if T.fees.settings()['enabled'] else 'off'}, "
          f"feed: {'on :' + str(fv['port']) + ' (' + ', '.join(fv['configured']) + ')' if fv['running'] else 'off'})",
          flush=True)
    if fv["error"]:
        print(f"feed not started: {fv['error']}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
