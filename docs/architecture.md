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
contiguous from 1, each migration runs in its own transaction, and
`Store.open()` migrates on open, so any command brings an older database
forward. Current schema (migration 11) covers the audit log, members,
resources and maintenance, bookings, pieces and their events, firing
programs, kiln loads and items, charges and payments, membership plans,
periods, freezes and the allowance ledger, glaze materials and stock
movements, glaze recipes and ingredients, and glaze batches, batch
events and applications.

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

Current state, stated plainly: Kilnkeeper has no structured logging, no
health command, no metrics command and no error-tracking integration.
The audit log is the record of what happened; typed errors with stable
codes are the record of what was refused.

Decisions, so the absence is a choice rather than an oversight:

- **No HTTP health or metrics endpoint.** There is no server; bolting
  one on to satisfy a checklist would add a network surface to a tool
  whose security model is "the file is the boundary".
- **No error-tracking service.** Sending crash reports to a third party
  contradicts the local-only model, and member data must never leave
  the studio machine. If diagnostics are added, they will be local:
  a `doctor` command (integrity check, schema version, file
  permissions) and structured logs to stderr are the honest versions
  for a CLI, and both are planned as product features, not signals.
- **Metrics are product reports**, computed from the database on
  demand (utilisation, revenue, piece aging), not telemetry. Nothing
  is collected or transmitted.

## Testing shape

Tests assert outcomes — exact cent amounts, error codes, exit statuses,
state after rollback — through the domain API and through `main()`.
Seeded property tests pin the arithmetic invariants (money splits,
window gaps, allowance ledger). Failure-injection tests prove multi-row
writes roll back whole. The README quick start is executed by a test
against a fresh database, so documented commands cannot silently drift
from the parser. Branch coverage is gated in CI at the measured floor,
which only ever ratchets up.
