# Where the IDL comes from

`pump.json` is the public IDL of the pump program (`6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`),
copied unmodified from [pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs),
file `idl/pump.json`.

| | |
|---|---|
| Upstream commit | `bc35796152027d2744ca02066d305438e34b67e7` (2026-11-20, "docs: protocol fee recipient rotation") |
| Checked | 2026-11-25: byte-identical to upstream at that commit |
| sha256 | `7616681ea557975f9f623ac211080f22a93060781eaf4765b0a488d980997207` |

Notes:

- The copy that the program publishes on chain (Anchor IDL account
  `AYgC53tU5BbP2NAnv5nConJxAdpQZctvmZK88pu69xRs`) was also read on 2026-11-25. It is older: 47
  instructions against 56 here. It lacks `buy_v3`, `sell_v3`, `buy_exact_quote_in_v3`,
  `sweep_creator_fee`, `sweep_protocol_fee`, `multi_hop_curve_swap` and three quote-control admin
  instructions, all of which are live on mainnet. The GitHub copy is the current one.
- Neither copy has a `create_v3`. A non-SOL pair is passed to `create_v2` as remaining accounts,
  which an IDL does not describe; see `docs/PAIRINGS.md`.
- The PumpSwap (`pump_amm`) and Pump Fees (`pump_fees`) IDLs are not vendored. The few
  instructions used from them are encoded by hand in `launcher/feetools.py`; their discriminators
  are re-derived in `tests/test_tools.py` and their account lists follow the upstream docs
  (`COLLECT_CREATOR_FEE.md`, `SWEEP_FEES.md`, `CREATOR_FEE_SHARING.md`).
- The upstream repository has no licence file. The IDL is an interface description published for
  integrators; it is redistributed here unchanged, with this attribution.

To update: replace `pump.json` with the upstream file, update the table above, run
`python -m pytest -q`, then `python -m launcher create --name T --ticker T --dev-buy 0.1 --dry-run`.
