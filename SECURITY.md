# Security

## The model

This is a local tool. There is no backend, no account, and no hosted signer.

- **Private keys stay on your machine.** Dev wallets are generated locally and stored in
  `<data dir>/wallets.json` (default `./.local/`, git-ignored). The file is plain JSON, protected
  only by your operating system account. Use a dedicated wallet per launch and keep only what
  that launch needs in it.
- **Keys are read in one place.** `launcher/wallets.py: keypair()` is called only from the two
  confirmed send paths, `launcher/create.py: launch()` (a create) and `launcher/ops.py: execute()`
  (fee claims, fee splits, closing empty token accounts, sweeps), each after its pre-send
  simulation has passed.
  `autosell` takes keys from a hidden prompt (or a file you manage) and keeps them in memory only.
- **No endpoint returns a secret.** The local UI's routes return public keys, balances, and
  counts. The offline tests assert this.
- **Nothing is sent without explicit confirmation.** CLI: `--send` plus typing the ticker (create),
  `CLAIM` / `CLOSE` / `FINAL` (fee and account tools), or the full destination address a second
  time (sweep). UI: per-process page token, same-origin check, the same typed text in the request
  body, a passing simulation, and a single-send lock.
- **A sweep has no default destination.** The address is typed by you each time and is never
  stored. There is no feature that spreads funds across wallets or routes them through hops.
- **The UI binds to 127.0.0.1.** It has no authentication beyond the page token because it is
  not meant to be reachable from anywhere else. Do not put it behind a tunnel, a reverse proxy,
  or `0.0.0.0`.
- **Secrets in configuration.** `PINATA_JWT`, `ANTHROPIC_API_KEY`, and any RPC URL that embeds a
  key belong in `.env` (git-ignored) or your shell environment. The RPC URL is never printed or
  returned; logs and the UI show only `public` or `custom`.

## What this does not protect against

- Malware or another user on your machine reading `.local/wallets.json` or your `.env`.
- A malicious or compromised RPC endpoint. It cannot sign for you, but it can lie about state,
  drop your transaction, or observe it. Use an endpoint you trust.
- A compromised dependency. Dependencies are pinned in `requirements.txt`; review updates.
- Changes to the pump program. Always simulate before sending.
- The image fetcher: the UI will fetch an image URL you give it from your machine. Only paste
  URLs you trust.

## Before you publish a fork

Run a secret scan over the tree and the full git history. At minimum, check for base58 strings
of 64 to 88 characters, JWTs (`eyJ...`), `api-key` / `api_key` query strings, webhook URLs, and
absolute local paths. Never commit `.env`, `.local/`, wallet files, or mint pools.

## Reporting a vulnerability

Please do not open a public issue for anything that could put users' funds or keys at risk.

Report privately through GitHub's "Report a vulnerability" (Security Advisories) on this
repository. Include what you found, how to reproduce it, and the impact. You should get an
acknowledgement within a few days. Please give maintainers reasonable time to ship a fix before
disclosing publicly.

Never include a real private key, seed phrase, or API key in a report.
