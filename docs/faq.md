# Frequently asked questions

## Does Kilnkeeper send email or SMS?

No. Notifications are an outbox: `notify generate` queues templated
messages, `notify export` writes a `0600` file for the studio's own
mail tool, and `notify import-results` records what that tool
reported. Nothing in the package opens a network connection, and a
`sent` status records the operator's assertion, never a network
result. See the `notify` section of the command reference.

## Why is my piece still "trimmed" after joining the firing queue?

The queue row is the waiting record; the piece keeps its input state
(`trimmed` for bisque, `glazing` for glaze). The `bisque_queued` and
`glaze_queued` states mean the piece is inside a planned or firing
load. Adding a queued piece to a load assigns its queue entry;
removing it, or cancelling the load, returns it to waiting with its
place preserved.

## A later queue entry fired before mine. Is that a bug?

Not necessarily. Packing is greedy fit-skip: entries are considered
in queue order (priority, then waiting time, with a fourteen-day
aging bump), and an entry that does not fit the remaining kiln
capacity is skipped with a stated reason rather than blocking the
load. `queue suggest` shows exactly which entries were skipped and
why, and `queue show` reports an indicative position, not a promise.

## Why does the balance message not say "past due"?

Billing has no due dates, so the aged-balance generator uses a
heuristic — an old positive charge and no recent payment — and the
wording stays honest: "balance outstanding". The thresholds are
flags on `notify generate` (`--grace-days`, `--quiet-days`,
`--min-balance`), and generation is idempotent, so running it on a
schedule never queues duplicates.

## Can I run two desks against the same database?

Yes, on one machine or a shared filesystem with working file locks:
every multi-row write runs in one `BEGIN IMMEDIATE` transaction, so
conflict checks cannot race. Multi-machine network access is out of
scope; the database file is the studio's to back up (see the
runbook) and is created owner-only (`0600`).

## What happens if I re-run a command?

Mutations that raise money carry a sourced identity, so a retried
unload, enrolment or sale returns the existing charge instead of
billing twice. Manual payments and messages accept a request id
with the same replay semantics: the same id with different terms is
a conflict, never a silent second entry.
