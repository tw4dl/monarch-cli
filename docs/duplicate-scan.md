# Duplicate scan evidence and follow-up design

## Implemented

`transactions duplicates` reads visible and hidden transactions in bounded pages.
Each page has an independent timeout/retry budget. Optional private SQLite checkpoints
commit one complete page at a time. Resume checks the scope, reported total, saved
boundary page, and repeated native IDs. Offset pagination has no snapshot guarantee.

Current grouping is deliberately conservative about evidence: the output class is
`lookalike`, with a reason and native IDs, canonical account ID, date, signed amount,
and normalized merchant. Count-only summaries cover account, category, year, and
three evidence classes. Possible extra rows are multiplicity estimates, not deletion
recommendations. Verified-identity and source-backed counts remain zero because the
list API does not provide provenance suitable for either class. They are unavailable,
not proof that no source-backed duplicates exist.

## Planned source-aware enrichment

A separate, explicit evidence input is needed. Do not infer a source key from a
merchant, `plaidName`, amount, date, native ID ordering, or notes alone.

The input should map each native transaction ID to an original source type, account,
source key or bank reference, exact original source row, and its archived evidence
hash. Validate every mapping against fresh native detail and the immutable source.
Retain the mapping's provenance and mark missing or conflicting mappings held.

Evidence classes:

- **Repeated identity evidence**: same validated source key or scoped bank reference
  maps to multiple native IDs in the same canonical account. Show the evidence;
  this is still not deletion approval.
- **Source-backed candidate**: independent Mint/Quicken observations describe one
  economic event, with a documented one-to-one mapping and source multiplicity.
  Equal full source-row contents can support a candidate, but legitimate repeated
  identical rows must remain possible until multiplicity is reviewed.
- **Lookalike**: only heuristic account/date/amount/merchant agreement. Never call
  this a confirmed duplicate.

Group details should retain original dates, signed amounts, descriptions, canonical
account and source identities, native IDs, source types, and a concise match reason.
Transfers in different accounts are different ledger sides, not duplicate copies.
Split parents and children need explicit relationships and must not be merged into
one event merely because amounts or dates match. Pending/posted pairs need separate
handling. Unresolved relationships stay held for review.

Duplicate cleanup requires exact-ID owner approval, fresh transaction and
account readback, and a verified balance-neutral API path. The current SDK single-delete
method exposes no balance-preservation switch. Hold deletion if balance preservation
cannot be established; record and re-read account balances around approved operations.
Never change an account balance as part of duplicate cleanup without separate approval.

## Live disposable-account verification, 2026-12-11

A temporary manual checking account, excluded from net worth, was used for this test.
Two synthetic transactions were created with `update_balance=False` and deleted through
different operations. No real transactions were changed. The temporary account was
removed and its absence verified afterward.

- Ordinary `deleteTransaction`: deleting a synthetic -1 transaction changed current
  balance from 100 to 101 and added a historical balance snapshot (one became two).
- Exact-ID `bulkDeleteTransactions`: deleting a synthetic -2 transaction left current
  balance at 101 and preserved both historical snapshots byte-for-byte after canonical
  sorting. Exact-ID readback confirmed the transaction was absent.

The tested bulk input used only `selectedTransactionIds: [TEST_ID]`,
`isAllSelected: false`, and `expectedAffectedTransactionCount: 1`. The response had
`success: true`, `affectedCount: 1`, and no payload errors. No retry was performed.

This proves the distinction for the tested manual checking account and API behavior
on that date. It does not establish identical behavior for every account type or
future API version. The first-class CLI `transactions delete` still uses ordinary
single deletion; this test does not change its implementation. Use `transactions bulk-delete ID... --dry-run` to
check exact IDs and `--yes` to apply a reviewed selection. Only active manual
checking accounts are supported. Each run archives the pre-write transaction
details and balance history privately, submits once, and checks every ID and
account afterward. An uncertain result requires manual reconciliation.
Source-aware classification remains planned.

## Deletion and recovery

A match is a review candidate. Never pipe scan results directly into deletion.
Review the IDs and keep one original. Preview the exact selection with
`monarch transactions bulk-delete 123 456 --dry-run`. Only after approval,
repeat the same IDs with `--yes` instead of `--dry-run`.

Only active manual checking accounts are supported. Hold all other account
types, pending transactions and splits. Ordinary `transactions delete` can
change balances and history. Never use it as a fallback.

The bulk command checks the current balance and history after the write.
This check cannot roll back a server change. On timeout, missing readback
or mismatch, stop. Preserve the private archive. Check each ID with
`transactions show`, then compare `accounts show` and `accounts balance-history`
with the archived state. Do not retry or adjust balances automatically.
Escalate unexplained differences to Monarch support.
