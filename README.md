# Haven

A local, open-source launcher for pump.fun coins. It builds the create transaction itself, shows
you exactly what it will do, simulates it, and sends it only when you explicitly confirm.

- **Your keys never leave your machine.** No server, no account, no telemetry, no hosted signer.
- **Dry run first.** Every launch can be built and simulated without sending anything.
- **Direct create.** Talks to the pump program (`create_v2`) through your own RPC endpoint. No
  third-party transaction builder and no deploy fee from this project.
- **One coin, one wallet.** One dev wallet signs one create, with an optional dev buy in the same
  transaction. Nothing else.
- **Any pair pump.fun allows.** SOL, USDC, a listed mint (tokenized stocks, majors, selected
  coins) or another pump.fun coin. See [Pairs](#4-pairs).
- **pump.fun's own create options.** Holder rewards, mayhem mode, a creator fee rate on custom
  pairs, and a separate creator (fee) address. See [Create options](#5-create-options).
- **Creator fee and wallet tools.** Claim fees from the curve and from PumpSwap, claim-all, split
  a coin's fees between addresses, close empty token accounts, sweep a wallet to an address you
  type. See [Creator fees](#6-creator-fees) and [Wallet tools](#7-wallet-tools).
- **No pump.fun login.** No account, no email, no browser wallet sign-in. See
  [No pump.fun login needed](#no-pumpfun-login-needed).
- **Radar included.** A read-only scanner that flags bundled and co-signed launches, and who
  bought in the creation block ([block0 fee](#block0-fee)).

> Status: early. Read the [disclaimer](#disclaimer) and run a dry run before anything else.

> Rather not install anything? The browser version of Haven is live at
> [havenlauncher.app/launch](https://havenlauncher.app/launch): your own wallet signs, nothing to download.

## What it does not do

This project deliberately has no code for, and will not accept contributions adding:

- bundle or sniper wallets in or around the create transaction
- wash trading, volume bots, or any fake activity
- cloning or impersonating existing coins or people
- mixer or hop funding of dev wallets
- scrapers for other products' private feeds
- holding or signing with your keys anywhere but your own machine

How this compares with commercial launchers, feature by feature: [docs/PARITY.md](docs/PARITY.md).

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
  [Radar](#8-radar-read-only) for the fields.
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
| Sending | The CLI sends only with `--send` plus a typed confirmation: the ticker for a create, `CLAIM` / `CLOSE` / `FINAL` for fee and account tools, the full destination address a second time for a sweep. The UI sends only from its own page (per-process token, same origin), with the same typed text and a passing simulation. |
| Local UI | Binds to `127.0.0.1` only. Do not expose it through a tunnel or reverse proxy. |
| Caps | Dev buy is capped (default 2 SOL, `LAUNCHER_MAX_DEV_BUY`). One launch at a time. A wallet that already launched is refused unless you override it. |
| Fees | This project takes no fee. See [Fee hook](#fee-hook). |

More detail, including how to report a vulnerability: [SECURITY.md](SECURITY.md).

## Quickstart

Requires Python 3.10+. No git? Download the zip from the
[latest release](https://github.com/havenlauncher/haven/releases/latest), unzip it, and start from
the second line below.

```bash
git clone https://github.com/havenlauncher/haven && cd haven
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
each a separate click. The settings row holds the pair picker and pump.fun's create options; the
wallet tools section shows balances and claimable creator fees and can claim, close empty token
accounts, or sweep a wallet, each after a simulation and a typed confirmation.

The **Feed** panel at the top is optional and bring-your-own: posts from your own X API token,
your own Telegram bot, RSS / Atom URLs and a local webhook, live, with a watchlist editor and a
"Launch from post" button that prefills a variant (the post's images are offered under a rights
warning, none selected). It starts only when a source is configured, and it never sends anything:
upload, Simulate and the typed LAUNCH are the same as by hand. Setup, costs and limits:
[docs/FEEDS.md](docs/FEEDS.md).

![UI screenshot placeholder](docs/screenshots/ui.png)

_Screenshots to be added: `docs/screenshots/ui.png`, `docs/screenshots/simulate.png`,
`docs/screenshots/radar.png`._

### 4. Pairs

A coin trades against one quote asset, fixed when it is created. SOL is the default.

```bash
python -m launcher quotes                         # the mints pump.fun lists (238 in the bundled snapshot)
python -m launcher quotes --check ZEC             # explain one pair, read from chain
python -m launcher create --name "My Coin" --ticker MYCOIN --quote USDC --dry-run
python -m launcher create --name "My Coin" --ticker MYCOIN --quote USDC --dev-buy 5 --dry-run
python -m launcher create --name "My Coin" --ticker MYCOIN --quote <mint of a pump.fun coin> --dry-run
```

| Pair | |
|---|---|
| SOL | Default. |
| USDC | `--quote USDC`. |
| A listed mint | `--quote <SYMBOL or mint>`. pump.fun keeps the list on chain: tokenized stocks and ETFs, majors (WBTC, WETH, ZEC, XMR, DOGE, ...), selected coins (PUMP, Bonk, ...). |
| Another pump.fun coin | `--quote <its mint>`. Any pump.fun coin that is not in mayhem mode and whose own chain of pairs ends in SOL or a listed mint, up to 5 deep. |
| Anything else | Not possible: the pump program refuses it. |

- `--dev-buy` is in the pair's asset (`--dev-buy 5` on a USDC pair spends 5 USDC). The dev wallet
  must already hold that asset. **Nothing is swapped for you.**
- A dry run works without holding it: the simulation uses a public holder as a stand-in payer and
  says so. A stand-in simulation can never be sent.
- Symbols are a convenience. A symbol is looked up in the bundled snapshot, the mint is re-checked
  against the live on-chain list, and a symbol that matches two mints is refused.
- Creator fees of a non-SOL pair are paid in the quote asset.

The account layouts, the full list of listed mints, and the mainnet simulations behind this are in
[docs/PAIRINGS.md](docs/PAIRINGS.md).

### 5. Create options

These are pump.fun's own `create_v2` options. Each is a flag on `create` and a control in the UI.

| Flag | |
|---|---|
| `--creator <address>` | The address recorded as the coin's creator, which is where its creator fees go. Default: the dev wallet. Use it to send fees to a separate fee wallet from the first trade (for example one run by a fee-mode keeper). Claims always pay this address, whoever sends the claim. |
| `--holder-rewards` | Holder-rewards coin: the creator fee of every trade is set aside for holders and pump.fun pays it out. Nothing for the creator to claim. Permanent. |
| `--creator-fee-bps <n>` | Creator fee rate on custom pairs (listed mints and pump coins), up to the on-chain maximum (100 bps when this was written). `0` = pump.fun's standard schedule. Ignored by pump.fun on SOL and USDC pairs. |
| `--mayhem` | Mayhem mode: pump.fun's agent receives extra supply and trades the coin for its first 24 hours. SOL and USDC pairs only. Cannot be turned off afterwards. |
| `--cashback` | Deprecated by pump.fun: the program refuses it (`CashbackDeprecated`). The flag is kept so the simulation shows the refusal. Cashback on older coins can still be claimed (`fees claim-cashback`). |

Rules pump.fun can switch on and off are printed as warnings and settled by the simulation, which
names the program error if there is one (`SIM FAIL ix 0: MayhemModeQuoteMintNotAllowed (6071)`).

### 6. Creator fees

```bash
python -m launcher fees status                      # every local wallet (SOL pairs, coins launched here)
python -m launcher fees status --creator <address> --mint <mint>
python -m launcher fees claim --wallet 1            # dry run; add --send and type CLAIM
python -m launcher fees claim-all                   # every local wallet above --min (default 0.001)
python -m launcher fees claim --wallet 1 --quote USDC          # fees of USDC-paired coins
python -m launcher fees claim --wallet 2 --creator <fee wallet>  # wallet 2 only pays the fee
python -m launcher fees share --mint <mint> --wallet 1 --share <addrA>:70% --share <addrB>:30%
python -m launcher fees distribute --mint <mint> --wallet 1
python -m launcher fees claim-cashback --wallet 1
```

- A creator fee can be waiting in four places: on the bonding curve, in the pump creator vault,
  on the PumpSwap pool, and in the PumpSwap creator vault. `claim` sweeps the first and third into
  the vaults and empties both vaults in one transaction. PumpSwap fees of SOL-paired coins arrive
  as wrapped SOL and are unwrapped in the same transaction when the creator is the one sending.
- Fees still sitting on a curve or pool are only counted for coins the tool knows about: the ones
  launched from this install, plus any `--mint` you pass.
- The on-chain claim is permissionless and can only pay the coin's recorded creator. That is why
  a local wallet can claim on behalf of a `--creator` fee wallet without holding its key.
- `share` splits one coin's creator fee between up to 10 addresses. It creates the fee-sharing
  config if needed and sets the split in the same transaction. **pump.fun allows this once per
  coin: the split is final.** Only the coin's creator can send it; you type `FINAL` to confirm.
- `distribute` pays a coin's accumulated fees out to its shareholders. Anyone can run it.

### 7. Wallet tools

```bash
python -m launcher wallet balances                  # SOL, tokens, claimable fees, empty token accounts
python -m launcher wallet close-empty               # dry run; add --send and type CLOSE
python -m launcher wallet sweep --wallet 1 --to <address>            # SOL
python -m launcher wallet sweep --wallet 1 --to <address> --tokens   # tokens first, then SOL
```

- `close-empty` closes token accounts with a zero balance and returns their rent (about 0.002 SOL
  each) to the wallet. Accounts that hold tokens are never touched.
- `sweep` moves everything from one local wallet to the address you pass with `--to`. There is no
  default destination and no address book. With `--send` you type the full destination again.
- There is no "distribute to many wallets" command. Funding a dev wallet is one plain transfer
  that you make yourself.

### 8. Radar (read-only)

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

### 9. Autosell (optional, off by default)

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
| `LAUNCHER_SIM_PROXY` | from chain | Funded public address used as the simulated payer when the dev wallet is empty (or lacks the pair's quote token). |
| `LAUNCHER_QUOTE_BUY_SLIPPAGE_BPS` | `300` | Non-SOL pairs: headroom on the dev buy's minimum tokens out. |
| `LAUNCHER_FEE_LAMPORTS`, `LAUNCHER_FEE_RECIPIENT` | `0`, unset | Fee hook, off. |
| `BLOCK0_FEE_BPS` | unset (`rate TBA`) | pump.fun block0 fee rate in basis points, used only by the radar's estimate. |
| `X_BEARER_TOKEN`, `TELEGRAM_BOT_TOKEN`, `FEEDS_*` | unset | Optional feed sources and the local feed endpoint (port `8861`). See [docs/FEEDS.md](docs/FEEDS.md#settings). |

## How the transaction is built

- **v1 transaction format** (`0x81` prefix, priority fee and compute limit in the header,
  signatures at the end). Create plus dev buy is about 1.5 KB, too large for a v0 transaction.
- `pump.create_v2`: Token-2022 mint with the metadata stored in the mint. By default mayhem mode,
  cashback and holder rewards are off, the creator is the dev wallet and the creator fee is the
  protocol default; see [Create options](#5-create-options).
- A non-SOL pair is not a different instruction. It is the same `create_v2` with 3 to 12 extra
  (remaining) accounts; see [docs/PAIRINGS.md](docs/PAIRINGS.md).
- With a dev buy only: `AssociatedToken.CreateIdempotent`, then `pump.buy_v2` on a SOL pair or
  `pump.buy_exact_quote_in_v2` on any other pair.
- A dev buy on a pump-coin pair or a holder-rewards coin needs two facts only the program knows
  before the coin exists (the starting reserves, and the creator address it records). The launcher
  reads both from a create-only simulation of the same mint, then builds the real transaction.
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
launcher/   core: config, RPC client + IDL decoder, transaction builder (pumptx), pairs (quotes),
            creator-fee tools (feetools), wallet ops + shared send path (ops), metadata upload,
            wallets, vanity mint pool, fee hook, CLI (python -m launcher)
web/        local UI (python -m web), 127.0.0.1 only
feeds/      bring-your-own social feed + launch-from-post drafts (python -m feeds), shown in the UI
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
transactions. `tests/test_pairs.py` rebuilds a real mainnet pump-coin-pair create and its dev buy
and compares every account; `tests/test_tools.py` checks each fee and wallet instruction against
the public IDL and the documented layouts.

## Third-party material

`launcher/idl/pump.json` is the public pump program IDL from
[pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs), unmodified; the commit
and checksum are in [launcher/idl/SOURCE.md](launcher/idl/SOURCE.md).
`launcher/data/quote_mints.json` is a snapshot of on-chain data (pump.fun's listed quote mints and
each mint's self-declared symbol). This project is not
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
