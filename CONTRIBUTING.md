# Contributing

Thanks for helping. This project is small on purpose; the rules below keep it trustworthy.

## Ground rules

1. **Never commit a secret.** No private keys, keypair files, seed phrases, API keys, JWTs, RPC
   URLs with keys, or webhook URLs. Not in code, tests, fixtures, screenshots, issues, or PR
   descriptions. If you leak one, rotate it first, then tell a maintainer.
2. **No real keys in tests.** Tests generate throwaway keypairs and run offline. A test must
   never send a transaction.
3. **Keys stay local.** No change may send a private key, or anything derived from one other
   than a signature, to any network service. No telemetry.
4. **Every send stays behind an explicit confirmation**, and every send stays simulated first.
5. **Out of scope, and will be closed:**
   - bundle or sniper wallets in or around the create transaction
   - wash trading, volume generation, or any fake activity
   - cloning or impersonating existing coins, projects, or people
   - mixer or hop funding of wallets
   - scrapers for other products' private or paid feeds
   - anything that hides what a transaction does from the person signing it
6. **The fee hook stays off by default** with no default recipient. Changes to `launcher/fees.py`
   need a maintainer's sign-off and a README update.

## Setup

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pytest -q
python -m launcher create --name "Test" --ticker TEST --offline
```

## Before you open a pull request

- `python -m compileall -q launcher radar autosell web tests scripts` passes.
- `python -m pytest -q` passes.
- If you touched the transaction builder, paste the output of a mainnet
  `python -m launcher create ... --dry-run` (simulation only) in the PR.
- If you touched instruction accounts or data layouts, say where the layout came from (IDL
  version, or a confirmed mainnet transaction signature).
- New dependencies are pinned and justified. Fewer is better.
- Keep comments and docs plain: say what the code does and why.

## Reporting bugs

Open an issue with what you ran, what you expected, and what happened. Public keys and
transaction signatures are fine to share. Private keys never are. For security problems, follow
[SECURITY.md](SECURITY.md) instead of opening an issue.
