# Pairings: what a coin can be paired with

A pump.fun coin trades against one **quote asset**, fixed at creation. SOL is the default. This
page says which other assets are possible today, how the create transaction changes, and how this
launcher handles each case. Everything below was read from mainnet on 2026-11-26 01:36 UTC and
checked by simulation; nothing was sent.

## Short answer

| Pair | Possible? | How to ask for it |
|---|---|---|
| **SOL** | Yes (default) | nothing, or `--quote SOL` |
| **USDC** | Yes | `--quote USDC` |
| **A mint pump.fun lists** (237 today: tokenized stocks and ETFs, majors such as WBTC / WETH / ZEC / XMR / DOGE, tokens named after private companies, and selected coins such as PUMP, Bonk, $WIF, Fartcoin) | Yes | `--quote <SYMBOL>` or `--quote <mint>` |
| **Any other pump.fun coin** ("pump coin pairing") | Yes, if it is not a mayhem-mode coin and its chain ends in SOL or a listed mint. Up to 5 coins deep | `--quote <mint of that coin>` |
| Any other token (not listed, not a pump coin), e.g. JUP | **No**: the program refuses it (`UnsupportedQuoteMint`) | - |

```bash
python -m launcher quotes                      # the listed mints (bundled snapshot)
python -m launcher quotes --live               # re-read the list from chain
python -m launcher quotes --check <mint|SYMBOL>   # explain one pair, including a pump coin's chain
python -m launcher create --name "My Coin" --ticker MYCOIN --quote USDC --dev-buy 5 --dry-run
```

## How a non-SOL create works on chain

There is no separate instruction and no extra argument. `create_v2` takes the pair as
**remaining accounts** after its 16 fixed accounts:

| Pair | Remaining accounts, in order |
|---|---|
| SOL | none |
| USDC (`Global.whitelisted_quote_mints`) | quote mint, the new curve's quote token account (writable), the quote's token program |
| Listed mint (`QuoteControl.mints`) | the same three + the quote-control PDA `6z6GDdfb2AjR9ZhJmAUQ5cipJCVxQvLJhB2H8mCwTFBP` |
| Pump coin | the same four + that coin's bonding curve, + its PumpSwap pool and the pool's base and quote vaults if it has migrated, + one such group for every coin below it on the chain |

- **Starting price.** USDC: `Global.initial_virtual_quote_reserves` (4,292 USDC). Listed mint: the
  value stored for it in `QuoteControl` (the last column below). Pump coin: computed by the
  program at create time from the live reserves of every coin on the chain, so that the new coin
  raises about what a SOL launch raises, counted in the quote coin.
- **Depth.** A coin paired with SOL, USDC or a listed mint has depth 0. A coin paired with a pump
  coin has that coin's depth + 1. `Global.max_curve_depth` is 5 today.
- **Creator fee.** On custom pairs (listed mints and pump coins) the creator can set the rate with
  `--creator-fee-bps`, up to `Global.max_configurable_creator_fee_bps` (100 bps today); 0 means the
  standard schedule (30 bps in simulation). On SOL and USDC the argument is ignored.
- **Mayhem mode** works on SOL and USDC only. **Holder rewards** worked on every pair simulated here.
- **Fees are paid in the quote asset.** Creator fees of a USDC-paired coin are USDC; claim them
  with `python -m launcher fees claim --quote USDC`.

Sources: `docs/instructions/COIN_CREATION.md` and `CREATE_WITH_PUMP_COIN_QUOTE.md` in
[pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs), the program's public
IDL (`launcher/idl/pump.json`), the on-chain `Global` and `QuoteControl` accounts, and real creates
on mainnet. One detail is not in the docs and comes from those real transactions: a *listed* mint
needs the quote-control account as a fourth remaining account.

## The dev buy on a non-SOL pair

`--dev-buy` is in the **pair's asset** (5 = 5 USDC on a USDC pair). The dev wallet must already
hold that asset: this launcher does not swap SOL into it for you. Buying the quote asset first
means either a PumpSwap / curve trade or a route through an aggregator, each a separate
transaction with its own slippage, and that is not something to hide inside a launch button.
Fund the wallet with the quote token yourself, then launch.

The buy uses `buy_exact_quote_in_v2`: it spends exactly the amount you typed and fails if fewer
tokens than the estimate minus 3% come back (`LAUNCHER_QUOTE_BUY_SLIPPAGE_BPS`). The dev-buy cap
`LAUNCHER_MAX_DEV_BUY` (2 SOL) is applied as the share of supply 2 SOL buys on a SOL pair (about
6.3%), so it means the same thing on every pair.

A dry run with a wallet that does not hold the quote token still works: the simulation uses a
public holder of that token as a stand-in payer, says so, and can never be sent.

## Checked on mainnet (simulation only)

Real creates used as references (2026-11-26 UTC):

- Listed pair (PUMP), 4 remaining accounts, dev buy with `buy_v2`:
  `3BooZ2PyZDWfSLi5ZLuDGR33LDeYMfu33s8EqFr8aRBnRQUwyKzU3DXyZbuZ3E3wjpxogPyak2eiGgNuPd58RQ1V`
- Pump-coin pair, quote coin migrated, 8 remaining accounts, dev buy with `buy_exact_quote_in_v2`:
  `56Q8tk7WU2pt7fyR6jpTpCfM26zdfqoNyN472DVxJv5hBte6MKwjEvhxEJkWTxUjxpJukMRXUd9P3Ss2Huo2XwgR`
- Pump-coin pair at depth 2, 6 remaining accounts:
  `3X7Xwxgdp65Mucjh7FpjN29hmuXUiKDNZDwgzdnuemeYFWRJYdApPdDzTQG5rsrzj1qdWfYxLW1iGKRKWDTc3pUJ`

`tests/test_pairs.py` rebuilds the second one offline and compares every account and the option
bytes with the real transaction.

Simulations of this launcher's own transactions (throwaway dev key, `simulateTransaction`):

| Case | Result |
|---|---|
| USDC pair, create only | OK, 124k CU, `virtual_quote_reserves` 4,292,000,000 |
| USDC pair + 5 USDC dev buy | OK, 314k CU, 1,233,148.67 tokens (estimate 1,233,148.92) |
| ZEC pair (listed) + 0.01 ZEC dev buy | OK, 293k CU, 2,496,140 tokens |
| PUMP pair (listed), creator fee 50 bps + 2,000 PUMP dev buy | OK, 315k CU, creator fee recorded as 50 bps |
| Pump-coin pair (migrated quote coin) + dev buy | OK, 417k CU, depth 1 |
| Pump-coin pair at depth 2, create only | OK, 178k CU, depth 2 |
| Holder rewards on a pump-coin pair + dev buy | OK, 386k CU |
| Mayhem mode on a ZEC pair | refused by the program: `MayhemModeQuoteMintNotAllowed` (6071) |
| JUP as the pair | refused before building: not listed and not a pump coin |

## Mints listed by pump.fun (238, snapshot 2026-11-26 01:36 UTC)

`usdc` = `Global.whitelisted_quote_mints`; `listed` = the `QuoteControl` account. 46 of
the listed mints are themselves pump.fun coins (address ends in `pump`). Symbols are whatever each
mint's own on-chain metadata says, so treat them as labels: **the mint address is the identity**,
and the list changes whenever pump.fun edits it. `python -m launcher quotes --refresh` rebuilds
the snapshot; every create re-checks the mint against the live list.

| Symbol | Source | Decimals | Mint | Starting quote reserves |
|---|---|---|---|---|
| SOL | default | 9 | `So11111111111111111111111111111111111111112` | 30 |
| USDC | usdc | 6 | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` | 4,292 |
| WBTC | listed | 8 | `3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh` | 0.0540258 |
| WETH | listed | 8 | `7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs` | 1.9447 |
| MU | listed | 6 | `MUxEsUKSMACyw5fZf68wxf5FLnZVhtU9CwH8uNNGay1` | 5.31516 |
| SPYx | listed | 8 | `XsoCS1TfEyfFhfvj8EtZ528L3CaKBDBRqRapnBbDF2W` | 4.56331 |
| CRCLx | listed | 8 | `XsueG8BtpquVJX9LVLLEGuViXUungE6WmK5YZ3p3bd1` | 67.0385 |
| SKHY | listed | 6 | `SKHYhSjuRWHgikq8eRKbtBbpABgJSkd7ytQV14i9EQ3` | 28.8424 |
| TSLAx | listed | 8 | `XsDoVfqeBukxuZHWhdvWHBhgEHjGNst4MLodqsJHzoB` | 8.59412 |
| QQQx | listed | 8 | `Xs8S1uUs1zvS2p7iwtsG3b6fkhpvmwz4GYU3gWAmWHZ` | 5.15304 |
| NVDAx | listed | 8 | `Xsc9qvGR1efVDFGLrVsmkzv3qi45LTBjeUKSPmx9qEh` | 21.6254 |
| SPCX | listed | 6 | `SPCXxcqXj6e5dJDVNovHN8744zkbhM2bYudU45BimGb` | 25.4783 |
| MSTRx | listed | 8 | `XsP7xzNPvEHS1m6qfanPUGjNmdnmsLKEoNAnHjdxxyZ` | 39.7772 |
| COINx | listed | 8 | `Xs7ZdzSHLU9ftNJsii5fCeJhoRWSC32SQGzGQtePxNu` | 30.7788 |
| GLDx | listed | 8 | `Xsv9hRk1z5ystj9MhnA7Lq4vjSsLwzL2nxrwmwtD3re` | 10.0413 |
| HOODx | listed | 8 | `XsvNBAYkrDRNhA7wPHQfX3ZUXZyZLdnCQDfHZ56bzpg` | 48.6764 |
| VIDAx | listed | 8 | `XsfCC9VL4DamVGNgdJpfLXB3sBVa158Gbx8sh7NzmTk` | 6,067.82 |
| AAPLx | listed | 8 | `XsbEhLAtcf6HdfpFZ5xEMdqW8nfAvcsP5bdudRLJzJp` | 9.18967 |
| MCDx | listed | 8 | `XsqE9cRRpzxcGKDXj1BJ7Xmg4GRhZoyY1KpmGSxAWT2` | 11.3651 |
| NKE | listed | 6 | `NKEda5nHhNGgjrE9nDdMvaEmkmJ96qqxzBVZEcKmjSg` | 89.5769 |
| DRAM | listed | 6 | `DRAMjSWR7HRfJKjRkvQWYL2bcaejaVhuxEcjf4pAY4Cw` | 91.933 |
| PLTRx | listed | 8 | `XsoBhf2ufR8fTyNSjqfU71DYGaE6Z3SUGAidpzriAA4` | 19.8034 |
| MSFTx | listed | 8 | `XspzcW1PRtgf6Wj92HCiZdjzKCyFekVD8P5Ueh3dRMX` | 6.61453 |
| BOT | listed | 6 | `BoTx8y9ynfdxf5ZjWtCoBVkff52qKA82ysaLU8ZM6d8T` | 176.425 |
| GOOGLx | listed | 8 | `XsCPL9dNWBMvFtTmwcCA5v3xWPSMEBCszbQdiLLq6aN` | 11.9811 |
| TTWO | listed | 6 | `TTWofwAge91oFhZs7kpQdyrVRkmevgM88xijGvQFbKo` | 14.6477 |
| GPRO | listed | 6 | `GPRR2u6NS5yBQHWGauoJ9HXgjrTH8dDsrBfTV5zAYvDH` | 6,021.43 |
| METAx | listed | 8 | `Xsa62P5mvPszXL1krVUnU5ar38bBSVcWAB6fmPCo5Zu` | 5.34995 |
| AMZNx | listed | 8 | `Xs3eBt7uRfJX8QUs4suhyU8p2M6DoUDrJyWBa8LLZsg` | 13.2933 |
| KOx | listed | 8 | `XsaBXg8dU5cPM6ehmVctMkVqoiRG2ZjMo1cyBJ3AykQ` | 32.8533 |
| GMEx | listed | 8 | `Xsf9mBktVB9BSU5kf4nHxPq5hCBJ2j2ui3ecFGxPRGc` | 121.202 |
| BRK.Bx | listed | 8 | `Xs6B6zawENwAbWVi7w92rjazLuAr5Az59qgWKcNb45x` | 5.71984 |
| SNDK | listed | 6 | `SNDKbwMUQvZhnLnxLduradgLHG5KrPuKwpnrkkGRhfH` | 5.38776 |
| AMC | listed | 6 | `AMC1qwR9KhiyrQBRPrxnfo4JfMeMZqEBvt5tgTytNNoc` | 1,025.91 |
| MRNA | listed | 6 | `MRNAzXzhNcaEXJPibHEn8cd4vyekCDiivTyEwswLUCT` | 14.7435 |
| AVGOx | listed | 8 | `XsgSaSvNSqLTtFuyWPBhK9196Xb9Bbdyjj4fH3cPJGo` | 10.827 |
| LLY | listed | 6 | `LLYuwZ33keFihgwoxXsBawy31AiRFLFSva32TYq5TvD` | 2.34762 |
| INTC | listed | 6 | `iNTCy1qTsUEZQe3DSocLz1ZXXai34Gdw8THQh5rxFaF` | 59.8959 |
| HYPE | listed | 9 | `98sMhvDwXj1RQi5c5Mndm3vPe9cBqPrbLaufMXFNMh5g` | 53.0824 |
| wXRP | listed | 6 | `6UpQcMAb5xMzxc7ZfPaVMgx3KqsvKZdT5U718BzD5We2` | 3,499.45 |
| XMR | listed | 12 | `WXMRyRZhsa19ety5erZhHg4N3xj3EVN92u94422teJp` | 6.32597 |
| NBIS | listed | 6 | `NBiSF3UaVUFtRzHwAfxyHsBCAZWGEKnMpewAE4oh7BG` | 37.1611 |
| MRVL | listed | 6 | `MRVLSjkR2ceUBukujaD3xCyHP1H3B2SzpsNTZF546jo` | 24.5997 |
| BA | listed | 6 | `BArimz1PcKZr8PcPh3tcZ2dg4S7FJLk3cw6R5F8GsHKg` | 19.8638 |
| DJT | listed | 6 | `DJTu7vi8norVzdVAffgvb39VP7wjKeTsgaMBJrzfxvoF` | 885.218 |
| HIMS | listed | 6 | `HiMSSzzwkZkrXJ4PGVJRdtfLaANeAztjjcgk5Dxe7Lwx` | 224.066 |
| IBM | listed | 6 | `BMKdM4yUxX12moFqVk195k7coMbaybd4RUKCUdm7D1Sk` | 13.389 |
| JNJ | listed | 6 | `JNJg1znKdF712Phe7L7z52AATAvEjEytBdN2w8Lnh1Y` | 11.8086 |
| LULU | listed | 6 | `LULUmT9VMttkfAJE236LXJcYJ2tTP7nunrSWR5G1BdS` | 30.4845 |
| MGM | listed | 6 | `MGMuubtUEirmkhfEQdmGUh4pr7HuUdMWcZXFtpPbVJD` | 95.9338 |
| PFE | listed | 6 | `PFER6ENqP8r8NF3CqVt4mFowxsin3V5MLidBNQFCC3x` | 114.19 |
| QUBT | listed | 6 | `QUBTAD8C9bMU9LvmMNgKPhrmBGbHvxpu6vfWQtThxxw` | 711.254 |
| RDDT | listed | 6 | `RDDTGbhHwVXfyCvQMXzzowKjf5qrYBZAnehoXW83ooh` | 35.8304 |
| RIVN | listed | 6 | `RcZmt84VMJv9bDhKqmw1uWDahYrUT468VwAChTnfD8p` | 279.068 |
| SHOP | listed | 6 | `SH55hfaipFAbwT42nQYhRoM5o5t61QpkmJ6p62vXB3m` | 24.7462 |
| SNAP | listed | 6 | `SNAPcESrvnH8yUdgeMF6xm1hym9b6hW6s8YeqeHdZFz` | 660.868 |
| UPS | listed | 6 | `UPSqUeMHcWbkdg784XuBUEF9DtySSnW9ur5LAVdcuB9` | 29.1931 |
| LIT | listed | 8 | `EicWvteVi2fWepEzS3FYWsnuPoP6caZfjnKqNvydLjCH` | 1,325.04 |
| TAO | listed | 9 | `taoC6xyv2v8tDLcev4uaGUgV4vdQsWJrGft2kcBRrBY` | 17.8923 |
| DOGE | listed | 8 | `DoGEV7LASBkQbibMc5k5vKnTZoMg423GpJ5QtJEGfm7R` | 58,092 |
| MORPHO | listed | 8 | `Morpho2VPeTr2E1Jx6monxCzF7mqwUnjz74RdwLXYyP` | 2,041.87 |
| SV151 | listed | 6 | `SV151D5pjygAKA8aJJcKzm4wFnRX5G92Fye94jQJk7g` | 15,612.3 |
| PEAQ | listed | 9 | `PEAQjk7SRS6rXHVFFmpRr7zrC4g5ZuEebpwTxvaLr3b` | 167,427 |
| PSG | listed | 9 | `5eyib4qghYGHNh7VvxSFGYLFJSanjq9hug9fR52kksnm` | 10,756 |
| PONS | listed | 8 | `poNSfquKq512ApeYjVghwViSun4x1MhCqHVH2Paq4jN` | 37,195.3 |
| SLX | listed | 6 | `SLXdx4BUt2v9uJQNzWqSfzTJ9UKLUDsvxHFMEEdrfgq` | 91,020 |
| CHIP | listed | 9 | `chipCAT7vi5CZtbZsn9z7iMPXvFwyAnKz3QFu8XVuHm` | 120,170 |
| BILL | listed | 8 | `Bi11Je4MH3PpyCNiuTAepRbsA5U6DK3DJy79ZFthddX` | 713,846 |
| CASHCAT | listed | 8 | `CashcatZMRn4Jv8sPQZUSsbTLi2PcPe1ssqbHcnaJqSS` | 75,983.7 |
| PUMP | listed | 6 | `pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn` | 1.2662e+06 |
| BULL | listed | 6 | `BULL151gUXcFV5wXEUqu9Am2L7Qt4bTJRLRuAUjkcspC` | 821.034 |
| COST | listed | 6 | `CZEB3WNZuF2Yz1z2H81RcCk8T7fsw82KB33zqamASVsg` | 2.96579 |
| DELL | listed | 6 | `DELL2aRKQz7DMq5DrKLtkn47ZCnbxXPZXrSGbkmd13wy` | 10.9159 |
| ANSEM | listed | 6 | `9cRCn9rGT8V2imeM2BaKs13yhMEais3ruM3rPvTGpump` | 170,597 |
| DKNG | listed | 6 | `DKNGQFNGQmoBdXSRGKJ8tTu7uPDasw5JDcfMmWniNfow` | 187.994 |
| ORE | listed | 11 | `oreoU2P8bN6jkk3jbaiVxYnG1dCXcYxwhwyK9jSybcp` | 40.3251 |
| GRND | listed | 6 | `GRNDYDpqwpCm6jVxpbh4xT5AM4r3p391qYsKTHqgaET2` | 241.818 |
| DNUT | listed | 6 | `DNUTsCvKbKwu2RM72cUuW3TD9YpzArzACcqYQssjPLSk` | 1,031.9 |
| WEN | listed | 6 | `WENAZ2WyPbmgvUcKfQ8hyMDfBQP9bZ65hsZ5KTFrRGZ` | 372.325 |
| HTZ | listed | 6 | `HTZsLG4zqaNvWMwXSLHH3GG5KyJpKwpBRsKVdMG6hvzP` | 3,131.03 |
| SPHR | listed | 6 | `SPHRp8cZaSQBTp1KMNP4V1X821SXhXWt4Q2yLdyHzju` | 25.3559 |
| MON | listed | 8 | `CrAr4RRJMBVwRsZtT62pEhfA9H5utymC2mVx8e7FreP2` | 293,074 |
| DFDVx | listed | 8 | `Xs2yquAgsHByNzx68WJC55WHjHBvG9JsMB7CWjTLyPy` | 1,429.04 |
| AAVE | listed | 8 | `AavE1kKKnesPw4MuRJmJ9jZs9QzEE8CPxQ3ViczUDfc1` | 34.4659 |
| Pnut | listed | 6 | `2qEHjDLDLbuBgRYvsxhc5D6uDWAivNFZGan56P1tpump` | 123,723 |
| MOODENG | listed | 6 | `ED5nyyWEzpPPiWimP8vYm7sD7TD3LAt3Q3gRTWHzPJBY` | 116,307 |
| ZEREBRO | listed | 6 | `8x5VqbHA8D7NkD52uNuS5nnt3PwA8pLD34ymskeSo2Wn` | 170,593 |
| ALCH | listed | 6 | `HNg5PYJmtqcmzXrv6S9zP1CDKk5BgDuyFBxbvNApump` | 109,712 |
| neet | listed | 6 | `Ce2gx9KGXJ6C9Mp5b5x1sn9Mg87JwEbrQby4Zqo3pump` | 164,526 |
| pippin | listed | 6 | `Dfh5DzRgSvvCFDoYc2ciTkMrbDfRKybA4SoFbPmApump` | 170,316 |
| PUMPCADE | listed | 6 | `Eg2ymQ2aQqjMcibnmTt8erC6Tvk9PVpJZCxvVPJz2agu` | 240,097 |
| OTC | listed | 6 | `MukLDtJ8Cx9DxLbeyLRSWPSposTMWuwHANbuaudpump` | 2.005e+06 |
| Bert | listed | 6 | `HgBRWfYxEfvPhtqkaeymCQtHCrKE46qQ43pKe8HCpump` | 400,825 |
| GOAT | listed | 6 | `CzLSujWBLFsSjncfkh59rUFqvafWcY5tzedWJSuypump` | 306,235 |
| aura | listed | 6 | `DtR4D9FtVoTX2569gaL837ZgrB6wNjj6tkmnX9Rdk9B2` | 763,028 |
| CHILLGUY | listed | 6 | `Df6yfrKC8kZE3KNkrHERKzAetSxbrWeniQfyJY4Jpump` | 443,775 |
| fone | listed | 6 | `CTPoyCwkjMvoJwU4xvZZqoD8tiYk6yDchySiN5gGpump` | 5.355e+06 |
| Buttcoin | listed | 6 | `Cm6fNnMk7NfzStP9CZpsQA2v3jjzbcYGAxdJySmHpump` | 618,731 |
| ACT | listed | 6 | `GJAFwWjJ3vnTsrQVabjBVK2TYB1YtRCQXRDfDgUnpump` | 364,749 |
| TripleT | listed | 6 | `J8PSdNP3QewKq2Z1JJJFDMaqF7KcaiJhR7gbr5KZpump` | 1.88446e+06 |
| VINE | listed | 6 | `6AJcP7wuLwmRYLBNbi825wgguaPsWzPBEHcHndpRpump` | 349,829 |
| Cupsey | listed | 6 | `6NwarBvDkXhByqVp2Qkq5i9XbtA2B3Bwe8SWGu9vpump` | 1.71614e+06 |
| hSOL | listed | 9 | `he1iusmfkpAdwvxLNGV8Y1iSbj4rUy6yMhEA3fotn9A` | 38.8175 |
| SKR | listed | 6 | `SKRbvo6Gf7GondiT3BbTfuRDPqLWei4j2Qy2NPGZhW3` | 359,336 |
| Bonk | listed | 5 | `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263` | 1.52488e+09 |
| $WIF | listed | 6 | `EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm` | 25,550.7 |
| TRUMP | listed | 6 | `6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN` | 3,693.71 |
| MET | listed | 6 | `METvsvVRapdj9cFLzq4Tr43xK4tAjQfwX76z3n6mWQL` | 15,595.3 |
| ALON | listed | 6 | `8XtRWb4uAAJFMP4QQhoYYCWR6XXb7ybcCdiqPwz9s5WS` | 1.8093e+06 |
| CHILLHOUSE | listed | 6 | `GkyPYa7NnCFbduLknCfBfP7p8564X1VZhwZYJ6CZpump` | 7.55031e+06 |
| SPX | listed | 8 | `J3NKxxXZcnNiMjKw9hYb2K4LUxgwB6t1FtPtQVsv3KFr` | 12,059 |
| GIGA | listed | 5 | `63LfDmNb3MQ8mw9MtZ2To9bEA2M71kZUUGq5tiJxcqj9` | 2.37897e+06 |
| PENGU | listed | 6 | `2zMMhcVQEXDtdE6vsFS7S7D5oUodfJHE8vd1gnBouauv` | 753,343 |
| RAY | listed | 6 | `4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R` | 2,457.74 |
| TOAD | listed | 6 | `A13oRB9FFaiUjfi6LdCg6p9ka1u8SfGkUFs4SKvPpump` | 8.17739e+06 |
| USDUC | listed | 6 | `CB9dDufT3ZuQXqqSfa1c5kY935TEreyBw9XJXxHKpump` | 2.2935e+06 |
| Tokabu | listed | 6 | `H8xQ6poBjB9DTPMDTKWzWPrnxu4bDEhybxiouF8Ppump` | 3.43585e+06 |
| 67 | listed | 6 | `9AvytnUKsLxPxFHFqS6VLxaxt5p6BhYNr53SD2Chpump` | 3.10608e+06 |
| gork | listed | 6 | `76EDL5qNcte2ZH29quTaFzagXjWAEY83CATEjyA6pump` | 3.03391e+06 |
| KINS | listed | 6 | `Tqj8yFmagrg7oorpQkVGYR52r96RFTamvWfth9bpump` | 8.00112e+06 |
| Percolator | listed | 6 | `8PzFWyLpCVEmbZmVJcaRTU5r69XKJx1rd7YGpWvnpump` | 2.4757e+07 |
| Jotchua | listed | 6 | `BcHEaaTCvycPwwsJ9yQTXdHP9X2gCLkznDbZ8VySpump` | 1.9891e+06 |
| ZCAT | listed | 9 | `HcRLc9VDgjLeK154xDawfb1dmVJ98DoSqcwTHGqiDeJR` | 188,395 |
| STONK | listed | 9 | `6GmAFSYs4gk3FDao5FzzySQpPZaWsa4rUJHacpMpUNgx` | 104,183 |
| FLWS | listed | 6 | `FLWSojG1gB5VStYR3Sb4nQFRt43UBYkqih1j2CpVLqgd` | 1,788.68 |
| LINK | listed | 9 | `LinkhB3afbBKb2EQQu7s7umdZceV3wcvAUJhQAfQ23L` | 362.173 |
| SCHH | listed | 6 | `SCHHJ3jRdSjeFEVAaLrnYdx3Brphn92Ys7z1qkiCtPX` | 138.726 |
| SOLANGELES | listed | 6 | `8wxkvAfEns76yBzu4MnbV7VnXWjg3iDPA9uwAQ6cpump` | 9.59786e+06 |
| PTN | listed | 6 | `PTNzAfFAB4LvoUQEUUGrFMyUoRLExMYjH6CcfyQfsVP` | 582.899 |
| FLY | listed | 6 | `FLYRq3en8r2Z69gN3KyAnDrvnitEJNkwPYY7favinHeD` | 175.84 |
| BROS | listed | 6 | `BRVaZKg6J9iF2BEsdpsxJ9NyvN9PPxPZuoQUX2v8qqkk` | 92.1998 |
| AMD | listed | 6 | `AMD8XwJXgQ9WV45Wyj9yFLejxzf2J6VM1PJY8bJEjeES` | 7.87364 |
| LUV | listed | 6 | `LUV9GB51PNZNRyzzyYK3rtqFfvDvWtRiXZ34wVq2HrX` | 72.2681 |
| WULF | listed | 6 | `WULFeyfrj1VJKD9HhRTcW8R4g5HefUA11HDEdBv2WxD` | 321.71 |
| RUM | listed | 6 | `RUMsPfFZFnN1ZmGANwP7FNMJMjKH4m9RiMePrtVtLe7` | 825.623 |
| PAID | listed | 6 | `98kfF7rmsg1QDUEoCqNE7g7M1FdrTt92TEp2CLzypump` | 3.08212e+06 |
| USO | listed | 6 | `USNv3NkKA27Dh4nsHJDPhW4VoEcTQmjoZyJt2dqdwFu` | 23.5036 |
| PEPE | listed | 4 | `PEPEqnuuCDbBC89p1u9vpnP1KQ2oj1xTcQBsjt9X55m` | 9.4292e+08 |
| BB | listed | 6 | `BBosJLw8ZzoATiEyywiifx7AgmrD2Cm3XjFWbhbRhChy` | 385.223 |
| CATE | listed | 6 | `Ai66LHZG9MCzg1WKdawwqduVAXpNDUuV8M3uyq5ppump` | 191,898 |
| JEANPHIL | listed | 6 | `GTBxUiw6wJdmmkCGZgRHLyYxqu1vG4KtRpeox6yDpump` | 1.5155e+06 |
| baton | listed | 6 | `Hg5Ja55T5wESq4vyFoiVCMeHXtGyVA69X2UHq8hgpump` | 920,777 |
| pill | listed | 6 | `DvdmEnztCmXwBnAbedD48XVGZJSxq31zNvnyftXdpump` | 8.99351e+06 |
| CODEC | listed | 6 | `69LjZUUzxj3Cb3Fxeo1X4QpYEQTboApkhXTysPpbpump` | 946,187 |
| NEAR | listed | 9 | `3ZLekZYq2qkZiSpnSvabjit34tUkjSwD1JFuW9as9wBG` | 1,070.18 |
| MANIFEST | listed | 6 | `BCdwQBAn8dYB5YjTsoB6TdHAWokxv28k2oZUodERpump` | 1.25031e+06 |
| INJ | listed | 9 | `1NJMqVM4PadjuzYmeB7zV7q7DV8oB3ExaQCd9x6KsLz` | 543.976 |
| MICHI | listed | 6 | `AywAYdNJnSLSXwKWYxDciPjqGRnwp4iZdQptuuQTpump` | 1.30432e+06 |
| BP | listed | 9 | `BPxxfRCXkUVhig4HS1Lh7kZqV6SPJhzfEk4x6fVBjPCy` | 3,816.72 |
| UNI | listed | 8 | `uniHfuPhEQSrtpzXpJZDCSq53yaejKKpNhFUiKoHKHV` | 690.944 |
| FWDI | listed | 6 | `FWDtiB5fXHdVAewPqvHPL2dh4aBC1C6GacQbePoQXKjz` | 962.802 |
| BABA | listed | 6 | `BABANGA4JE7Kkam4nTrALAwAVgsNJUuFJnnkF7S16BZp` | 38.2841 |
| BOBO | listed | 6 | `4nV5gNwwP68zUDat26ySChREqVaQaLudfJBkSgEzpump` | 934,581 |
| CYPH | listed | 6 | `CYPHuMmCL1GxJWa2tsPhLKykC7GrHJTCHwbXD4g5uawK` | 2,002.71 |
| ARB | listed | 8 | `ARBzQTYDCW2KnVEjs1Mc81LekB1ibVFZKbSVmorkoT9d` | 28,578.1 |
| LMAO! | listed | 6 | `H74CYmXgMkYHYuSRsZt6RJb4NYp2u72Vw8BS5huApump` | 7.00615e+06 |
| ZAUTH | listed | 6 | `DNhQZ1CE9qZ2FNrVhsCXwQJ2vZG8ufZkcYakTS5Jpump` | 2.45518e+06 |
| Jimothy | listed | 6 | `Ge87EtsjwRQbHaqQmKRno69RFTwh9bfSsm99XNxTpump` | 2.78305e+06 |
| ZEC | listed | 8 | `A7bdiYdS5GjqGFtxf17ppRHtDKPkkRqbKtR27dxvQXaS` | 4.23568 |
| LMT | listed | 6 | `LMT3i1BHgixFqPUgcyteJhnEz2dpy9i3cYy4pi9BoeV` | 5.47437 |
| CARDS | listed | 6 | `CARDSccUMFKoPRZxt5vt3ksUbxEFEcnZ3H2pd3dKxYjp` | 20,128 |
| RBLX | listed | 6 | `RBLXDGRD64AtRamHMFVcjqne3Ar7NLWtFtYNtsrf1cE` | 59.5544 |
| SUI | listed | 8 | `suifhC9gU1VbJAPYPTBkHJyyyStKGLLYPVDTmPoqbvA` | 4,917.22 |
| URA | listed | 6 | `URARfsinxCRw4JpvQhuT4CxavdZXZEMjv9ZwWmWpwag` | 118.592 |
| COPX | listed | 6 | `CzLTZppPdZtTjyq3WGpHLstoc3GLhu7zH5Zg6xUa6Gv5` | 56.1148 |
| IONQ | listed | 6 | `NQ5hSuXQZrbnrwcDVk2qN73njjd3E3v3badYHnj5thF` | 136.604 |
| APE | listed | 9 | `C1MHyoTJpRTeS9AQCyspNVu2EWAYCZwmJ1jNkEArFP1f` | 45,686.1 |
| ARM | listed | 6 | `ARMbSB1MBRQrY6PNMao1HdQ431VafC6JRJCsGZ2Yv3iJ` | 19.7998 |
| USELESS | listed | 6 | `Dz9mQ9NzkBcCsuGPFJ3r1bS4wgqKMHBPiVuniW8Mbonk` | 45,131.3 |
| CLAW | listed | 6 | `739dnZEG4yaBWFsY8L8ZwrfhGG6dhtCSercW8Umspump` | 541,392 |
| biketyson | listed | 6 | `CbyTNf7UPzvewHh4Zp6umogM2RWahhmGRJWLJnPwpump` | 3.03168e+07 |
| Fartcoin | listed | 6 | `9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump` | 40,173.1 |
| TROLL | listed | 6 | `5UUH9RTDiSpq6HKS6bp4NdU9PNJpXRXuiw6ShBTBhgH2` | 150,586 |
| CRWV | listed | 6 | `CRWVJeR2yEZuDUKYfGuKCHvLz8ywn4LGvovHfy5WiFmi` | 75.6155 |
| ZAMA | listed | 9 | `4Zp52aF4hZi9fzH19xpbWKYKQvgLyCN67KFbrQDqeTKh` | 57,273.5 |
| IREN | listed | 6 | `RENzhrJQgmAnfcLhU1U5XwAMc6TC15UA6jCbPBaasnj` | 246.232 |
| SQQQ | listed | 6 | `SQQQAa3gUxgnqcEsdjPA4RQNQBgB97TnG2hJhk2WaGE` | 67.2347 |
| NPC | listed | 6 | `7GUnr7krtQhJwd6ASY2VUprd9t4c64zcgCsjdmZepump` | 2.41657e+08 |
| cbLTC | listed | 8 | `cbLTC4T5NpzSUtQ7ekgEMZGaUPVJY1ko6BUikqa4gGf` | 76.1796 |
| WOJAK | listed | 6 | `8J69rbLTzWWgUJziFY8jeu5tDwEPBwUz4pKBMr5rpump` | 3.65105e+06 |
| e/acc | listed | 6 | `CbcyNo7m1amFWqEQm2m4PLv1UNvpcL3C1Ujm6AkzpKoU` | 1.86909e+07 |
| HODL | listed | 6 | `Hh3oTaqDCKKfdBgsQEvxp9sUwyNf8x9qmKqEMLBWpump` | 2.38118e+06 |
| EWY | listed | 6 | `EWY4owSJYMpwN33qGDu5gGxpkQkpMJu8ZUsQJaNZG5dv` | 25.1727 |
| NOK | listed | 6 | `N7Q5fYX7YRnDQksfdBKnoUb3awm92n7QNAD35X3Rq1X` | 444.519 |
| cbADA | listed | 6 | `cbADAmv9issuPfhFwyQG3xac4DGPd1LDSt1oz7vwJsg` | 22,630.7 |
| RKLB | listed | 6 | `RKLBnAXGqv31iZomqsuAWkQm1aqC7JwwvbCfzGdqAhz` | 68.2485 |
| NFLX | listed | 6 | `NFLX7qV57zuVxCoHy3s1jiGZyALraLNwttbxdvmYJLJ` | 55.3176 |
| BE | listed | 6 | `BEBVfXZ8uCxRBuunEbW9wcq9r7W9ySNo14oJBJkDgpZx` | 20.798 |
| QNT | listed | 8 | `qntUzPUsJ51abNP7VYNxkmsQ4RnvEZAhavUxsCxpxH4` | 22.7579 |
| ONDO | listed | 8 | `ondohH8Vssxiqcy5u6Efi4AYN17KZrzQtv2a91dnrgW` | 11,435.9 |
| PUSA | listed | 6 | `PUSAG1stksTcAoK9MjinEHUwAYRJsbovywYCk37m6hy` | 2,985.23 |
| BLK | listed | 6 | `BLKKYfF41c6xRPrtX1rdYbxLE1xxEdZUnxQsB5hcZ8Nf` | 2.91432 |
| Agency | listed | 6 | `7VertkgF9KLhxxJXHX6uaWuoYZTP9LdGj2bWmVXVpump` | 4.57331e+07 |
| CLAUDIA | listed | 6 | `H7TuvDxEKygh27zGfGcjKG8JGWgrbyKpPtvJEpGosfas` | 2.40697e+08 |
| SHIB | listed | 4 | `shib5gSoVKPjwkXrxRk7SbQFzb2R9rQB3TgQWYX4RwW` | 9.17185e+08 |
| EWZ | listed | 6 | `EWZzCki1igp2y73UyUM4RCG4QUVMQAtnrQUVNaDHzDxJ` | 107.958 |
| swordcat | listed | 6 | `5tCju6YNxHq5zrA6tGndr6F7TK42mpUFmeE31cSFpump` | 5.45472e+06 |
| PLAGUE | listed | 6 | `CscZaq5twomhUkvCY8Jdd1tge32L4Yj9FbkFFEZQpump` | 2.28688e+08 |
| CBRS | listed | 6 | `CBRSFBbQPpp77NpMcwbTN6fhBHmZM94oFLJvruytw4Fi` | 36.3337 |
| VVV | listed | 8 | `VVV4UdRywr7SLafPHzqXwRCw7myXkmgCtitXUvj8g8c` | 107.433 |
| RACE | listed | 6 | `RACEyWiM2ztEZcJx2AHXU2eWjhxU57x3vXn92b39dLD` | 8.0686 |
| WLD | listed | 8 | `WLDTE73PPdfFFjhpBz8Yuhvx5N45gvgEgyMXqwa3rFn` | 13,631.3 |
| ASTER | listed | 8 | `ASTERYpc2EhivYWSbtuWPuCMdXtZGmHwtH93NqYVw45Z` | 6,701.37 |
| RIOT | listed | 6 | `RUKx7nBgm94pwRPbVm99xYVdcTDTUyGs8Cw3VSYQXHf` | 193.888 |
| W | listed | 6 | `85VBFQZC9TZkfaptBWjvUw7YbZjy52A6mjtPGjstQAmQ` | 386,431 |
| STRK | listed | 9 | `HsRpHQn6VbyMs5b5j5SV6xQ2VvpvvCCzu19GjytVSCoz` | 107,477 |
| XPL | listed | 8 | `XPLTrL1ZH3tZJBdFWbbtrNjK9qoqZWfuhQJnXibbdfT` | 69,609.5 |
| PSOL | listed | 9 | `pSo1f9nQXWgXibFtKf7NWYxb5enAM4qfP6UJSiXRQfL` | 41.9631 |
| CMG | listed | 6 | `CMGi497VQA9RiHVWpQi5B847vN8RLaEwcMhB5kEUhkAQ` | 87.9798 |
| TSM | listed | 6 | `TSM2Hiuf7Z9REcwZFQvsBEekBYCYziWBABfFnj6V6gQ` | 9.44432 |
| AVGO | listed | 6 | `AVGoo4BQGsEfAmu4HU2deZTaTmLoqB3q3EzKXqAANGYD` | 10.9 |
| UVXY | listed | 6 | `UVXY4ojmAMTaPwUmrRmcuxWHjMHCbz3BxX2RBMzjYKx` | 129.581 |
| CHWY | listed | 6 | `CHWYHz2zfKajomqPV9it26n7vu7AgZZfqGHXCWtGWuJg` | 162.867 |
| OURA | listed | 9 | `Pre9atBqkocK1QngFy7Q7zvyQictEFpXdLi6bZ2qnYy` | 53.5782 |
| POLYMARKET | listed | 9 | `Pre8AREmFPtoJFT8mQSXQLh56cwJmM7CFDRuoGBZiUP` | 26.5834 |
| KALSHI | listed | 9 | `PreLWGkkeqG1s4HEfFZSy9moCrJ7btsHuUtfcCeoRua` | 3.61174 |
| FIGUREAI | listed | 9 | `PreZad18qfPtbxNpMtMuAuX2zVpvkEU8DnJx56faCWd` | 20.7218 |
| NEURALINK | listed | 9 | `PrekqLJvJ3qVdXmBGDiexvwUTF4rLFDa6HWS4HJbw9S` | 7.9481 |
| ANDURIL | listed | 9 | `PresTj4Yc2bAR197Er7wz4UUKSfqt6FryBEdAriBoQB` | 24.6674 |
| ANTHROPIC | listed | 9 | `Pren1FvFX6J3E4kXhJuCiAD5aDmGEb7qJRncwA8Lkhw` | 5.53499 |
| OPENAI | listed | 9 | `PreweJYECqtQwBtpxHL171nL2K6umo692gTm7Q3rpgF` | 2.84579 |
| WLFI | listed | 6 | `WLFinEv6ypjkczcS83FZqFpgFZYwQXutRbxGe7oC16g` | 77,440.9 |
| ABNB | listed | 6 | `ABNB56TteaTZG1S3DY2W8VMncQmHMvNCGaZgAba49CLP` | 18.9702 |
| AMZN | listed | 6 | `AMZNw7cwU9L9c7ewZXxTws2PwQYxBGm2Rxg3FLDBJz9B` | 13.2823 |
| NVDA | listed | 6 | `NVDAVuiB7hwd3m5Wa1JuHNovPaPG6BH1QNztbKFxNjv` | 21.6501 |
| AAPL | listed | 6 | `AAPLEDt8RpzPgXyhvFzkMBofvFSQw9gpeMCoUdPdLnB8` | 9.22745 |
| ICE | listed | 6 | `CEQnejxG1FPzMS6UiLbcxNiMKrZM3x6GTZucpJoSeByy` | 18.5743 |
| SPY | listed | 6 | `SPYBo66VJPFjh1pXMb9Le53kDYWTK1zzYVDeVRWtsbi` | 4.57962 |
| MNST | listed | 6 | `MNSTy46haEN7sEaeXAWBXG6zHaRikCvqf3krAEDzxr2` | 76.8397 |
| PRIVACY | listed | 6 | `DGuudmnJZ6yeFJTQEM1FgFeWB7dz2mo8sqjRqDWDfhLn` | 4,678.03 |
| OPNW | listed | 6 | `oPNWKYTYJyEs2RbpjUXfCTxrNtiTjTcz3ipvUvBBAH2` | 6,652.8 |
| JENSEN | listed | 6 | `5kop9u6Dg5iSmJ3qBnL3SsazBZkcAY3nw3wJrAq4h2gK` | 3,555.14 |
| QQQ | listed | 6 | `QQQvDYxG7g11Rr4rnaJqDddmP9ocH74YhE3mDaG37R9` | 5.15081 |
| MUSK4 | listed | 6 | `ysPp2Bt2j2UQu2tZwtSJz7JxyrmQ8GJcNJE5NyDoS5a` | 3,630.96 |
| FRONTIER | listed | 6 | `58QyXQ1UDgHh64EiTsCeevVM9cLPqBDNf3qZE6EdfUhZ` | 4,676.08 |
| MAG7 | listed | 6 | `MAG7thcoWx4Q77jkmWDzjcTstsMkExUiMhc7sMSwxtg` | 3,485.14 |
| GTA6 | listed | 6 | `GTA6ot7gjnojk8WwAoxKrqDkrLtCPtSfzAikk6zu2koH` | 3,174.42 |
| ANT | listed | 6 | `ANTBTZQ1EUuTxUs3tfeampxdqTWPHmwyJmcWj4xoAyNe` | 38.9714 |
| SBF | listed | 6 | `SBFfiiCTiBDdkw6zbFsG7iEe2GJLxkN5h1u55b1mxjY` | 3,249.68 |
