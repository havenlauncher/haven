# PROJECT_NAME

A local, open-source launcher for pump.fun coins. It builds the create transaction itself, shows
you exactly what it will do, simulates it, and sends it only when you explicitly confirm.

- **Your keys never leave your machine.** No server, no account, no telemetry, no hosted signer.
- **Dry run first.** Every launch can be built and simulated without sending anything.
- **Direct create.** Talks to the pump program (`create_v2`) through your own RPC endpoint. No
  third-party transaction builder and no deploy fee from this project.
- **One coin, one wallet.** One dev wallet signs one create, with an optional dev buy in the same
  transaction. Nothing else.
- **No pump.fun login.** No account, no email, no browser wallet sign-in. See
  [No pump.fun login needed](#no-pumpfun-login-needed).
- **Radar included.** A read-only scanner that flags bundled and co-signed launches, and who
  bought in the creation block ([block0 fee](#block0-fee)).

> Status: early. Read the [disclaimer](#disclaimer) and run a dry run before anything else.

## What it does not do

This project deliberately has no code for, and will not accept contributions adding:

- bundle or sniper wallets in or around the create transaction
- wash trading, volume bots, or any fake activity
- cloning or impersonating existing coins or people
- mixer or hop funding of dev wallets
- scrapers for other products' private feeds

## No pump.fun login needed

The launcher never touches the pump.fun website. It builds a `create_v2` instruction for the pump
program, signs it with a key that lives on your machine, and submits it through the RPC endpoint
you configure. That means:

- no pump.fun account, no email login, and no browser wallet sign-in
- nothing here depends on which sign-in methods the pump.fun website offers, so it keeps working
  when Phantom sign-in is removed from the site
- the coin is created by the same on-chain program the website uses, so it is listed on pump.fun
  like any other coin (`https://pump.fun/coin/<mint>`)

Anything that does need a pump.fun account (editing a profile, posting comments, livestreams) is
out of scope: do that on the website, with whatever login it offers.

## block0 fee

pump.fun has announced a "block0 fee" starting 4 December 2026. As announced:

- a wallet **other than the dev wallet** that buys in the same block (slot) the coin is created
  in pays an extra fee on that buy
- buys from the **dev wallet** in that block are not charged
- the rate has not been published, and pump.fun has said the fee may later extend to the blocks
  right after the creation block

How this project handles it:

- **Launcher.** The only buy it can make is the optional dev buy, from the dev wallet, inside the
  create transaction. That buy is not subject to the fee as announced. There is no feature for
  buying from other wallets in the creation block, and none will be added (see
  [What it does not do](#what-it-does-not-do)). The CLI and the UI show this notice before every
  create: "Buying from other wallets in the creation block pays pump's block0 fee from Dec 4. Buy
  from your dev wallet, transparently."
- **Radar.** Every tracked launch gets a `block0` analysis: the wallets other than the creator
  that bought in the creation slot, the SOL they spent and the share of supply they took, whether
  the dev wallet co-signed any of those buys, and a `block0_fee_exposed` flag. See
  [Radar](#4-radar-read-only) for the fields.
- **Rate.** `BLOCK0_FEE_BPS` is unset by default and the radar reports `rate TBA`. Set it (in
  basis points) once pump.fun publishes the rate and the radar adds `est_fee_sol`, computed as
  rate x SOL spent by non-dev buys in the creation slot. pump.fun has not published the exact base
  the fee is charged on, so that number is an estimate.

This section reflects the announcement, not on-chain behaviour that has been tested here. If the
final rules differ, the radar's `block0` facts (who bought, how much, co-signed or not) stay
valid; only the fee estimate depends on the rules.

## Safety model

| | |
|---|---|
| Keys | Generated and stored locally in `.local/wallets.json` (git-ignored). Read only at the moment of a confirmed send. Never logged, printed, uploaded, or returned by any endpoint. |
| Network | The only outbound calls are to the Solana RPC endpoint you configure, Pinata (if you upload metadata), a public post reader and the Anthropic API (both optional, for name suggestions). |
| Sending | The CLI sends only with `--send` plus typing the ticker. The UI sends only from its own page (per-process token, same origin), with a typed `LAUNCH` confirmation and a passing simulation. |
| Local UI | Binds to `127.0.0.1` only. Do not expose it through a tunnel or reverse proxy. |
| Caps | Dev buy is capped (default 2 SOL, `LAUNCHER_MAX_DEV_BUY`). One launch at a time. A wallet that already launched is refused unless you override it. |
| Fees | This project takes no fee. See [Fee hook](#fee-hook). |

More detail, including how to report a vulnerability: [SECURITY.md](SECURITY.md).

## Quickstart

Requires Python 3.10+.

```bash
git clone <repo-url> && cd <repo>
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                               # optional; defaults work for a dry run
```

### 1. Dry run (no keys, nothing sent)

```bash
# Build only: no network at all.
python -m launcher create --name "My Coin" --ticker MYCOIN --offline

# Build + simulateTransaction against your RPC. Read-only; uses a throwaway public key.
python -m launcher create --name "My Coin" --ticker MYCOIN --dev-buy 0.1 --dry-run
```

The output lists every instruction in the transaction, its size, the compute used, the estimated
cost, and any warnings. `--dry-run` is the default; `create` never sends without `--send`.

### 2. A real launch

```bash
python -m launcher wallet new --label first        # prints the PUBLIC key; fund it yourself
python -m launcher upload --name "My Coin" --ticker MYCOIN --description "..." --image ./coin.png
python -m launcher create --name "My Coin" --ticker MYCOIN --uri <metadataUri> --wallet 1 --dry-run
python -m launcher create --name "My Coin" --ticker MYCOIN --uri <metadataUri> --wallet 1 --send
```

`--send` re-runs the simulation with your wallet as the payer, shows the result, and asks you to
type the ticker before it signs.

### 3. Local UI

```bash
python -m web            # http://127.0.0.1:8860
```

Paste a narrative or a public post URL, pick or edit a name, upload or paste a metadata URI,
press **Simulate**, then **Launch**. Up to three variants side by side, each from its own wallet,
each a separate click.

![UI screenshot placeholder](docs/screenshots/ui.png)

_Screenshots to be added: `docs/screenshots/ui.png`, `docs/screenshots/simulate.png`,
`docs/screenshots/radar.png`._

### 4. Radar (read-only)

```bash
python -m radar            # watch new launches, log flagged ones to .local/radar.jsonl
python -m radar --report   # summarise the log
python -m radar --report --json   # block0 analysis per logged launch, one JSON object per line
```

Flags per launch: `custom-uri`, `bundleN` (outside SOL in the first second), `multi-buyer-tx`,
`dev-cosigned-bundle` (the dev wallet signed together with the "outside" buyers),
`cosigned-exit`, `fast-dev-sell`, `block0-outside-buy`. It never signs or sends and needs no
keys. The public RPC websocket is too rate-limited for continuous use; set your own endpoint.

Each logged launch also carries `block0_fee_exposed` and a `block0` object (see
[block0 fee](#block0-fee)):

| Field | |
|---|---|
| `slot` | Slot of the create transaction. |
| `complete` | `false` if not every transaction in that slot could be fetched. |
| `wallets` | One entry per non-creator wallet that bought in that slot: `wallet`, `buys`, `sol`, `tokens`, `pct_supply`, `cosigned_with_dev`. |
| `outside_wallets`, `outside_buy_txs` | Count of those wallets, and of the transactions carrying their buys. |
| `outside_sol`, `outside_pct_supply` | Total SOL they spent and share of total supply they took. |
| `dev_buy_sol`, `dev_pct_supply` | The creator's own buy in that slot (not charged, as announced). |
| `cosigned_with_dev`, `cosigned_wallets` | Whether the dev wallet signed a transaction carrying a non-creator buy, and for how many wallets. |
| `block0_fee_exposed` | `true` if any non-creator wallet bought in the creation slot. |
| `fee_bps`, `fee_rate` | `BLOCK0_FEE_BPS`, or `null` / `"rate TBA"` when unset. |
| `fee_in_effect` | Whether the coin was created on or after 2026-12-04 (UTC). |
| `est_fee_sol` | Estimated fee when a rate is set, otherwise `null`. |

### 5. Autosell (optional, off by default)

```bash
python -m autosell --dry           # simulate only
python -m autosell --test-live 3   # no keys: simulate on 3 live launches, read-only
```

Sells **your own** dev wallet's bag of **your own** coin a set time after your create lands. It
only signs for keys you type into its hidden prompt and holds them in memory only. A dev selling
right after launch is visible on-chain and gets flagged by trackers, including the radar in this
repo (`fast-dev-sell`). If you want holders, leave it off.

## Configuration

All settings come from environment variables or a local `.env` file (git-ignored). See
[.env.example](.env.example).

| Variable | Default | |
|---|---|---|
| `LAUNCHER_RPC_URL` | public mainnet endpoint | JSON-RPC endpoint. A private endpoint URL usually contains a key: treat it as a secret. |
| `LAUNCHER_WS_URL` | derived from the RPC URL | Websocket endpoint for radar and autosell. |
| `LAUNCHER_RPC_MIN_INTERVAL` | `0.28` | Seconds between RPC calls. |
| `PINATA_JWT` | unset | Needed only to upload image + metadata. Otherwise pass an existing `metadataUri`. |
| `LAUNCHER_IPFS_GATEWAY` | `https://ipfs.io/ipfs/` | Gateway prefix written into the metadata URI. |
| `ANTHROPIC_API_KEY` | unset | Optional model-written name suggestions (`pip install -r requirements-optional.txt`). |
| `LAUNCHER_DATA_DIR` | `./.local` | Wallet file, vanity mint pool, logs. |
| `LAUNCHER_PORT` | `8860` | Local UI port. |
| `LAUNCHER_MAX_DEV_BUY` | `2.0` | Hard cap on the dev buy, in SOL. |
| `LAUNCHER_MINT_SUFFIX` | `pump` | Vanity suffix for the mint pool. |
| `LAUNCHER_SIM_PROXY` | from chain | Funded public address used as the simulated payer when the dev wallet is empty. |
| `LAUNCHER_FEE_LAMPORTS`, `LAUNCHER_FEE_RECIPIENT` | `0`, unset | Fee hook, off. |
| `BLOCK0_FEE_BPS` | unset (`rate TBA`) | pump.fun block0 fee rate in basis points, used only by the radar's estimate. |

## How the transaction is built

- **v1 transaction format** (`0x81` prefix, priority fee and compute limit in the header,
  signatures at the end). Create plus dev buy is about 1.5 KB, too large for a v0 transaction.
- `pump.create_v2`: Token-2022 mint with the metadata stored in the mint. Mayhem mode is
  hard-coded off; cashback and holder rewards off; creator fee left at the protocol default.
- With a dev buy only: `AssociatedToken.CreateIdempotent`, then `pump.buy_v2` (SOL quote).
- Signers: the dev wallet and the new mint keypair. Nobody else.
- The mint comes from a locally ground pool of vanity `...pump` keys, or is random.

If the dev wallet is unfunded, the simulation uses a funded public account as the payer purely
to validate the transaction. The output says so, and a proxied simulation can never be sent.

pump.fun changes its program from time to time. If a simulation starts failing after an upgrade,
the IDL in `launcher/idl/` and the account lists in `launcher/pumptx.py` are the places to look.

## Fee hook

This project charges nothing, and the hook is **off by default**.

`launcher/fees.py` is a documented extension point for forks or a future hosted build. It does
something only if both `LAUNCHER_FEE_LAMPORTS` and `LAUNCHER_FEE_RECIPIENT` are set. Then one
plain System transfer to that address is appended to the create transaction, so it is paid only
if the launch lands, and it is listed in the simulation output and the launch log. There is no
default recipient, and amounts above 0.05 SOL are refused.

## Layout

```
launcher/   core: config, RPC client + IDL decoder, transaction builder, metadata upload,
            wallets, vanity mint pool, fee hook, CLI (python -m launcher)
web/        local UI (python -m web), 127.0.0.1 only
radar/      read-only bundle / co-sign / block0 scanner (python -m radar)
autosell/   optional dev-wallet sell (python -m autosell), off by default
tests/      offline tests: no network, no keys
scripts/    rename.py (placeholder -> project name)
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

The tests are offline. They check the transaction shape, the send gates, the fee hook default,
that wallet secrets never appear in any public view, and the radar's block0 analysis on synthetic
transactions.

## Third-party material

`launcher/idl/pump.json` is the public pump program IDL from
[pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs). This project is not
affiliated with or endorsed by pump.fun, Solana, Pinata, or Anthropic.

## Disclaimer

This is experimental software, provided as is, with no warranty (see [LICENSE](LICENSE)).

- **Not financial advice.** Nothing here is a recommendation to create, buy, or sell anything.
- **Use at your own risk.** Transactions are irreversible. Almost all coins launched on pump.fun
  go to zero. You can lose everything you put in, including fees and rent.
- **Dry run first.** Simulate every launch before sending it. A devnet RPC URL can be set, but
  the pump program's devnet state is not guaranteed to match mainnet and is untested here, so
  treat mainnet `--dry-run` as the reference check.
- **You are responsible for what you launch**, including the name, artwork, and any claims you
  make, and for following the laws that apply to you and the terms of the services you use.
- **You are responsible for your keys.** Back up `.local/wallets.json`. Nobody can recover it for you.

## License

MIT. See [LICENSE](LICENSE).
