# Changelog

Newest first. Dates are Pacific time.

## 2026-12-02

- Closing empty token accounts skips accounts that somebody else has the right to close and Token-2022
  accounts with a confidential balance. Either one used to make the whole close transaction fail.
- The wallet list counts only the accounts that close-empty will actually close, so the reclaimable rent
  it shows no longer includes frozen accounts.

## 2026-12-01

- A launch is written to the log before it is sent, and the result replaces that line. Closing the
  launcher while it waits for the result no longer frees the wallet or the vanity mint for a second
  launch.

## 2026-11-30

- Sends that were not seen to land are reported as "not confirmed yet", with a link to look them up,
  instead of as failed. A signed transaction can land after the launcher stops waiting.
- An unconfirmed launch counts as having used its wallet, and its vanity mint is not put back in the
  pool. Both could previously lead to a second launch or to a mint being used twice.
- An RPC error while checking a sent transaction no longer ends the wait.
- Removed an unused, out-of-date rent constant from the fee tools.
- The rent rate is read from chain, and the one-time vault deposit is shown.

## 2026-11-27

- First public version.
