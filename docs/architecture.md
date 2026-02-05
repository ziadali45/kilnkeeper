# Architecture

Kilnkeeper is a single-operator command-line tool. All state lives in one
SQLite file the studio owns; there is no server, no account system and no
network access. This document describes how the code is layered, which
invariants each layer owns, and the deliberate decisions (including the
ones that cost points elsewhere) behind logging, health and metrics.

## Layers

```text
CLI (kilnkeeper.cli.*)        parse arguments, call one domain function,
                              render the result, set the exit status
        |
Domain (members, resources,   every business rule: conflict checks, state
bookings, pieces, programs,   machines, pricing, ledger semantics
loads, billing, memberships,
materials, glazes, batches,
glazing)
        |
Store (store.py, schema.py)   one SQLite connection, append-only
                              migrations, transactions, audit writes
        |
SQLite file (0600)            the only state; CHECK constraints back the
                              domain invariants a second time
```

Supporting modules sit below the domain: `errors.py` (typed errors with
stable codes), `money.py` (integer cents, exact parsing and splitting),
`timewin.py` (half-open timezone-aware windows) and `render.py`
(text/JSON output).

Rules that keep the layers honest:

- The CLI contains no business rules. A handler translates arguments into
  one domain call and returns a JSON-ready payload; if a rule seems to
  belong in a handler, it belongs in the domain instead.
- Domain functions take the store explicitly and never read the
  environment or global state; the clock is injectable (`now`/`at`)
  wherever a rule depends on it.
- Renderers format only. Derivations — balances, prices, counts — are
  computed in the domain and handed over finished.

## Transactions and locking

Every multi-row write runs inside `Store.transaction()`, which issues
`BEGIN IMMEDIATE` so the write lock is taken before any check-then-write
rule reads state. That ordering is what makes the conflict rules sound:
two desks cannot both pass the capacity check for the last shelf unit,
because the second transaction cannot start writing until the first
commits, and it re-reads inside the lock. Nested calls join the outer
transaction rather than committing early, so a domain operation that
composes others (unloading a kiln charges every piece owner; a covered
booking consumes allowance and charges the remainder) is atomic as a
whole. Savepoints exist for per-row work such as imports.

Reads run outside explicit transactions on the same connection. The
database is opened with foreign keys on and a five-second busy timeout;
a locked or corrupt file surfaces as a typed environment error (exit 2),
never a traceback.

## SQL discipline

Values are always bound parameters. Identifiers never come from callers:
the few places that build SQL text (optional list filters, closed status
vocabularies) assemble only fixed fragments chosen in code, with every
value still bound. Aggregations that SQL can do (balances, state counts,
ledger sums) are done in SQL, not by loading tables into Python.

## Schema and migrations

`schema.py` holds append-only migrations; a shipped migration is never
edited, the next change is the next migration. Applied versions must be
contiguous from 1, all pending migrations run in one transaction, and
`Store.open()` migrates on open, so any command brings an older database
forward. Current schema (migration 62) covers the audit log, members,
resources and maintenance, bookings, pieces and their events, firing
programs, kiln loads and items, charges and payments, membership plans,
periods, freezes and the allowance ledger, glaze materials and stock
movements, glaze recipes and ingredients, glaze batches, batch
events and applications, waitlist entries, recurring booking series,
report indexes, class instructors and courses, scheduled offerings
with materialised sessions and explicit resource allocations,
enrolments with attendance, refund and clay ledgers and instructor
payments, shop products/listings/sales/returns/payouts, kiln
maintenance profiles and overrides, suppliers with price quotes,
purchase orders, lines and goods receipts, commissions with
milestones, piece links, payment links and cancellation refunds,
gift cards with their signed event ledger, promotion rules and
snapshot applications, exhibitions with entries and sales, and
staff with shifts, rota templates, unavailability and shift
payments, firing queue entries with rush fees on load items, and
notification templates, member preferences, the outbox and its
delivery records.
The migration list is split across `schema.py`, `schema_mid.py`,
`schema_late.py` and `schema_depth.py` in order; each file is
append-only SQL, which is why those files alone may exceed the
module size budget.

Conventions: money is integer USD cents; material stock is integer
milligrams; recipe percentages are integer basis points; timestamps are
UTC ISO-8601 strings; windows are half-open `[start, end)` so
back-to-back bookings touch without conflicting; lifecycle states are
closed vocabularies enforced by both the domain transition tables and
CHECK constraints. Nothing is deleted: members leave, resources retire,
recipes are superseded by new versions, ledger entries are voided with
a reason.

## Ledgers, derived balances

Four append-only ledgers carry the money-like state, all with derived
balances so a balance can never drift from the entries explaining it:

- **Billing** — charges minus payments, voided entries excluded.
  System charges carry a unique `(source_type, source_id, kind)` key,
  so a retried operation returns the existing charge instead of
  billing twice.
- **Allowance** — grant/consume/release/adjust events per membership
  period. Bookings and load items store gross price, covered amount
  and net price, so coverage is explainable after the fact. Cancelling
  or changing a membership is refused while future covered usage would
  otherwise stay free on top of the refund, and freezes must start in
  the future. Coverage is judged at the booking or load start instant
  only: a booking that starts inside the term (or inside the plan's
  grace window after the term) is covered for its whole length even if
  it ends after the term. Grace days are snapshotted at sale; during
  grace the remaining allowance stays usable and `membership show`
  reports `in_grace`. Refunds prorate over the freeze-extended window,
  because the extension is part of what the member bought.
- **Material stock** — signed milligram movements valued at weighted
  average cost; rounding residue stays in inventory, stock never goes
  negative, and a short ingredient aborts a batch mix before anything
  is consumed.
- **Batch volume** — initial volume plus signed events (applications,
  waste, measurement adjustments, water top-ups, discard).

## Errors and exit codes

Every expected failure is a typed error with a stable machine-readable
code. The CLI maps it to the documented contract: `0` answered, `1`
negative or partial answer (conflict, illegal transition, not found,
insufficient stock), `2` unusable input or environment (validation,
missing/locked/corrupt database). Argument-parsing failures also exit
`2`. Nothing is silently clamped, rounded or skipped: fractional cents
or milligrams, naive datetimes, unknown states and blank actors all
fail loudly. See the command reference for the full code table.

## Audit trail

Every mutation requires a non-blank `--actor` and appends an `audit_log`
row inside the same transaction as the change itself, so the trail can
never claim a change that rolled back. The actor name is attribution,
not authentication — see `SECURITY.md` for the threat model.

## Zero runtime dependencies

The runtime uses only the Python standard library (`sqlite3`, `argparse`,
`decimal`, `dataclasses`). For a desk tool that must keep working for
years on whatever machine the studio has, that is worth more than any
library convenience: installation is copying one package, and there is
no dependency that can break, be compromised, or demand an upgrade. The
dev toolchain (pytest, ruff, mypy, coverage, pip-audit) is pinned in
`uv.lock` and audited in CI; it never ships to the studio machine.

## Logging, health, metrics, error tracking

Kilnkeeper has all four observability signals, local by default:
structured logging on every command, a `healthcheck`/`doctor`
health command, `stats` and `metrics --prometheus` metrics, and
opt-in Sentry error tracking that is offline unless a DSN is
configured.

- **Logging is an allowlist.** Stdout is the product; logs go to stderr
  or `--log-file`, in text or JSON (`--log-format`), at `--log-level`
  (default `WARNING`, so a healthy run is silent; `--verbose` is INFO).
  Events carry only enumerated fields — command, actor, action, entity,
  ids, error code, exit status, duration — never names, emails, titles,
  notes, amounts, SQL, or audit `detail`. Mutation events are queued
  inside the transaction and flushed only after the outermost commit,
  so a rolled-back mutation is never announced. Configuration resolves
  flag over environment (`KILNKEEPER_DB`, `KILNKEEPER_LOG_LEVEL`,
  `KILNKEEPER_LOG_FORMAT`, `KILNKEEPER_LOG_FILE`) over defaults;
  `.env` files are not read.
- **Health is a command.** `doctor` (alias `healthcheck`, the
  container HEALTHCHECK) opens the database read-only —
  no creation, chmod, migration, or audit rows — and reports integrity,
  schema, stale and stranded state, and balance sanity. It reports; it
  never repairs. Exit 0/1/2 maps directly onto container healthchecks.
- **Metrics are a report.** `stats` computes one window of studio
  figures, and `metrics --prometheus` renders the same numbers as
  Prometheus text exposition (gauges, closed-vocabulary labels).
  `stats` computes one window of studio
  figures with aggregate SQL; ratios are basis points, `null` on a zero
  denominator. No utilisation percentage: opening hours are not
  modelled, so a denominator would be fabricated.
- **No HTTP health or metrics endpoint.** There is no server; bolting
  one on would add a network surface to a tool whose security model is
  "the file is the boundary".
- **Error tracking is opt-in.** `sentry-sdk` is an optional extra
  (`pip install .[sentry]`); with no `SENTRY_DSN` in the environment
  nothing is initialised and nothing leaves the machine. When a DSN
  is set, only unexpected exceptions are reported — typed domain
  errors are answers, not bugs — and events are scrubbed to the log
  allowlist (command, subcommand, exception type) before sending.

## Testing shape

Tests assert outcomes — exact cent amounts, error codes, exit statuses,
state after rollback — through the domain API and through `main()`.
Seeded property tests pin the arithmetic invariants (money splits,
window gaps, allowance ledger). Failure-injection tests prove multi-row
writes roll back whole. The README quick start is executed by a test
against a fresh database, so documented commands cannot silently drift
from the parser. Branch coverage is gated in CI at the measured floor,
which only ever ratchets up.

## Firing queue and notifications

The firing queue is a waiting record, not a piece state: a queued
piece stays `trimmed` or `glazing`, and the `*_queued` states still
mean "in an active load". Order is priority, then an aging bump
after fourteen days, then enqueue time. Load suggestion is greedy
fit-skip — explainable, and it never jumps a piece ahead of an older
one that fits — and it is read-only: a human creates the load.
Adding a queued piece to a load assigns its entry; removing it or
cancelling the load requeues it with its place preserved. Rush fees
snapshot per entry and fold into the load item at add-piece time;
allowance covers units, never rush.

Notifications follow the same local-only rule as the rest of the
system: messages are generated into an outbox, exported to a `0600`
file for the studio's own mail tool, and outcomes are imported back
as delivery records. Generation is explicit and idempotent by
dedupe key; there are no hooks in other domains, so a booking never
fails because a reminder could not be queued. Templates render with
a strict per-kind variable allowlist, recipients and bodies are
snapshotted at enqueue, opt-outs are honoured unless an override
reason is recorded, and audit detail carries kind, channel and
source only — never a recipient or a body.
