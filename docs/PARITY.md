# Parity with commercial launchers

How this project compares with three commercial pump.fun launchers: uxento, J7Tracker and Rapid
Launch. The goal is to match everything a legitimate launch needs and to refuse the rest in the
open.

**Status words**

- **done**: in this repository, with offline tests, and checked by mainnet simulation where it
  builds a transaction.
- **partly**: some of it is here; the cell says what is missing.
- **planned**: not built. Nothing stops it; it fits the rules of this project.
- **never**: will not be built, and a pull request adding it will be closed. The reason is given.

**Where the competitor columns come from.** A static read of each product's public web app code
(J7Tracker and Rapid Launch, November 2026) and of uxento's app and bundles (November 2026). A
"yes" means the feature is present in their client code or UI. It does not say how their servers
behave. "not seen" means it did not show up in that read, not that it does not exist.

## Launching

| Feature | uxento | J7Tracker | Rapid Launch | This project |
|---|---|---|---|---|
| Create on pump.fun | yes | yes | yes | **done**. Direct `create_v2`, built locally, simulated first. |
| Dev buy in the create transaction | yes | yes | not checked | **done**. From the dev wallet only. |
| SOL pair | yes | yes | yes | **done** |
| USDC pair | not seen | not seen | not seen | **done**. `--quote USDC`. |
| Listed-mint pairs (stocks, majors, selected coins) | not seen | not seen | not seen | **done**. 237 mints today, read from chain. See [PAIRINGS.md](PAIRINGS.md). |
| Pump-coin pairs (pair with another pump.fun coin) | yes (see note 1) | not seen | not seen | **done**. Any eligible coin, chains up to 5 deep. |
| Dev buy in the pair's asset | yes (note 1) | not seen | not seen | **done**. The wallet must hold the asset. |
| Buy the pair's asset from SOL for you | not seen | not seen | not seen | **planned**. As its own simulated, confirmed step (pump's `multi_hop_swap`), not hidden inside the launch. |
| Holder-rewards coin | yes (note 1) | not seen | not seen | **done**. `--holder-rewards`. |
| Mayhem mode | not seen | not seen | not seen | **done**. `--mayhem`. |
| Creator fee rate on custom pairs | yes (note 1) | not seen | not seen | **done**. `--creator-fee-bps`, capped at the on-chain maximum. |
| Creator = a separate fee wallet | yes (note 1) | yes (fee targets) | not seen | **done**. `--creator <address>`. |
| Cashback coin | not seen | yes (`cashbackExclusive`) | not seen | **done as far as pump.fun allows**: pump.fun retired cashback creates; the flag exists and the simulation shows the refusal. |
| Vanity `...pump` mint | not checked | not checked | not checked | **done**. Ground locally. |
| Metadata and image hosting | yes | yes (own subdomains) | yes (own metadata host) | **done** with your own Pinata key. Their hosting is not needed. |
| Simulate before every send | not seen | not seen | not seen | **done**. Every send path refuses on a failed simulation. |
| Saved presets that deploy without a prompt | yes | not seen | not seen | **never**. Every send is confirmed by typing. A preset that spends SOL on its own is how money gets lost. |
| Up to three variants of one idea | not seen | not seen | not seen | **done**. Each from its own wallet, each its own click. |
| Bundle wallets buying in the create | yes | yes | yes (`mode: "bundle"`) | **never**. It fakes outside demand. The radar flags it. |
| Sniper wallets with a delay | yes | yes | yes (`mode: "snipe"`) | **never**. Same reason. From 4 December 2026 pump.fun also charges a block0 fee on it. |
| Wash volume ("Wash" task, "supplyWashing") | yes | yes | not seen | **never**. Fake activity. |
| Vamp: clone a live coin's name, art and links | not seen | yes (`/api/vamp-fetch`) | not seen | **never**. Impersonation. |
| Reuse an earlier coin's image for the same narrative | yes (`past_coin_match`) | not seen | not seen | **never** as a one-click copy. The feeds draft only offers the post's own images, with a rights warning. |
| Launch on bonk.fun, bags, Jupiter Studio, Raydium LaunchLab | not seen | yes (pump, bonk, bags) | yes (many) | **planned**. Each needs its own builder, IDL source and simulations. Raydium LaunchLab (bonk.fun) first. |
| Other chains (BSC, Base, Ethereum, Monad, ...) | not seen | yes | yes | **planned**, later. Solana first; another chain is a separate builder and signer. |

Note 1: one of the real transactions used as a reference here (a pump-coin pair, holder rewards,
30 bps creator fee, a separate creator address, dev buy in the quote coin) also carries a plain
0.01 SOL transfer to an address that begins `uxto`. That is consistent with it having been sent
through uxento, but it is an inference from one transaction, not something uxento states.

## Finding something to launch

| Feature | uxento | J7Tracker | Rapid Launch | This project |
|---|---|---|---|---|
| Live social feed (X, Truth Social, Instagram, TikTok, YouTube, Telegram, Binance Square, news) | yes. Their servers scrape about 2,300 X handles and push to the app | yes | tweet to deploy | **done**, as a bring-your-own feed ([FEEDS.md](FEEDS.md)): X through your own API token, Telegram through your own bot, RSS / Atom, and a local webhook, shown live in the launch page's Feed panel with per-source status and your X daily budget. No scraping, so sources with no API or feed of their own (Instagram, TikTok) are not covered. The adapters are tested offline against the documented API shapes; none has been run against a live account in this repository. |
| Post to prefilled launch form | yes | yes | yes | **done**. The launch page takes a post URL or text and prefills name, ticker, description and images. A feed card has a "Launch from post" button that prefills a variant from the post; its images are offered under a rights warning with none selected. Upload, simulate and the typed confirmation are unchanged. |
| Name and ticker suggestions | yes (their model, up to 16 per post) | not seen | not seen | **done**. Keyword heuristic, or your own Anthropic key. |
| Scraping someone else's private or paid feed | n/a | n/a | n/a | **never**. That includes these three products' feeds. |
| AI image edit, face crop, GIF search | yes | not seen | yes (GIF search) | **planned**, with your own key, as optional helpers. |
| Watched accounts, groups, mutes, sounds | yes | yes | not seen | **done** for watchlists, groups and mutes, edited in the Feed panel. Sounds and chat rooms are out of scope. |
| Copy-trade tasks and signal presets | not seen | yes | not seen | Not planned. This is a launcher, not a trading bot. |

## Speed

| Feature | uxento | J7Tracker | Rapid Launch | This project |
|---|---|---|---|---|
| Regional transaction servers | not seen | yes (Frankfurt, New York, Los Angeles, Singapore) | latency ping host | **planned**. Today you pick the RPC endpoint, so you already choose the region. Planned: an optional relay you host yourself that only forwards transactions that are already signed. It never sees a key. |
| v1 transaction with the fee in the header | n/a | n/a | n/a | **done** |
| Route prewarm for the first trade | not seen | not seen | yes | Not planned. It serves the sniper flow. |

## Wallets

| Feature | uxento | J7Tracker | Rapid Launch | This project |
|---|---|---|---|---|
| Where keys live | not checked | **their server receives an encrypted private key** (`/api/send-supply`) | not checked | **Local only.** Keys are generated and stored on your machine and read only inside a confirmed send. **Never** anything else. |
| Generate a fresh wallet per launch | not checked | yes (wallet list and import) | not checked | **done** |
| Import an existing key | not checked | yes | not checked | **planned**. Into the local wallet file only. |
| Balances overview | not checked | not checked | not checked | **done**. `wallet balances`, and the wallet tools section of the page. |
| Sweep SOL and tokens out | not checked | yes (send supply, server side) | yes (token transfers) | **done**. `wallet sweep --to <address>`. The destination is typed twice and never stored. |
| Close empty token accounts for the rent | not seen | not seen | not seen | **done**. `wallet close-empty`. |
| Spread SOL across many wallets | not checked | yes (`/api/distribute`) | through a mixer (next row) | Not built. Its main use is funding bundle and sniper sets. If a plain "fund one fresh wallet from this one" is added, it will be a single direct transfer. |
| Fund wallets through a mixer | not seen | not seen | yes (`/mixer/quote`, `/mixer/disperse`) | **never**. It exists to hide that the wallets are yours. |

## Fees and earnings

| Feature | uxento | J7Tracker | Rapid Launch | This project |
|---|---|---|---|---|
| What the tool charges | about 1% + 0.75% (third-party figure); 0.01 SOL seen on one create (note 1) | about 1% (third-party figure) | not checked | **0.** The fee hook exists for forks and is off, with no default recipient. |
| See claimable creator fees | not checked | yes | not checked | **done**. `fees status`: curve, pump vault, pool, PumpSwap vault. |
| Claim creator fees | not checked | yes | yes | **done**. SOL and quote-asset pairs, bonding curve and PumpSwap, including fees pump's v3 trades leave on the curve or pool. |
| Claim all wallets | not checked | yes (`claimFeeAll`) | yes (`/wallets/pump/claim-all`) | **done**. `fees claim-all`. |
| Claim for a separate fee wallet | not checked | yes | not checked | **done**. The claim is permissionless and pays the recorded creator. |
| Split a coin's creator fee | yes (`pumpFeeSplit`) | yes (`feeSplitEnabled`) | not seen | **done**. `fees share`: pump's own fee-sharing config, up to 10 addresses. Final after it is set, by pump.fun's rule. |
| Fill the split automatically from addresses found in a post | yes, on by default | not seen | not seen | **never**. A final, irreversible split is typed by you. |
| Pay a split out to its shareholders | not checked | not checked | not checked | **done**. `fees distribute`. |
| Cashback claim | not checked | yes | not checked | **partly**. Bonding-curve cashback (`claim_cashback_v2`, SOL and quote assets) is done. PumpSwap-side cashback is planned. |
| Referral payouts | not seen | yes | not seen | Not applicable. There is no referral scheme and no fee to share. |
| Autosell the dev buy | yes | yes (slider) | not checked | **done**, off by default, SOL pairs only, and labelled: a fast dev sell is visible on chain and the radar flags it. |

## Only here

| Feature | |
|---|---|
| Open source, MIT | Read every instruction before you sign it. |
| No login, no account, no server | pump.fun's site login is never used. |
| Radar | Flags bundled, co-signed and block0 launches, including what the three products above produce. |
| Offline build | `--offline` builds the create with no network at all. |
| Program errors by name | A failed simulation says `MayhemModeQuoteMintNotAllowed (6071)`, not a hex code. |

## Planned, in order

1. Radar: read each tracked coin's metadata links, so a feed card can show who already launched
   off the same post (the index and the lookup are built; the scanner does not record links yet).
2. Buy the pair's asset from SOL as its own step (`multi_hop_swap`), so a quote-asset dev buy does
   not need a trip to another app.
3. PumpSwap-side cashback claim; import an existing key into the local wallet file.
4. Autosell on non-SOL pairs, and pump's smaller v3 trade instructions.
5. A self-hosted relay for already-signed transactions (regional speed without sharing keys).
6. Other Solana launchpads: Raydium LaunchLab / bonk.fun, bags, Jupiter Studio.
7. Other chains.

## Never

Bundle or sniper wallets in or near the create. Wash volume. Cloning a live coin. Mixer or hop
funding. Keys held or used anywhere but your machine. Scrapers of other products' private feeds.
Sends without a typed confirmation.
