# Kilnkeeper

Kilnkeeper is a command-line operations system for a community ceramics
studio. It tracks members and memberships, bookable studio resources
(pottery wheels, kilns, shelf space), bookings with conflict detection,
the lifecycle of every clay piece from throwing to pickup, kiln loads and
firing programs, glaze recipes and material inventory, firing fees and
member balances, and an audit trail for every mutation.

It is a single-file-database tool: all state lives in one SQLite file the
studio owns, created with owner-only permissions. There is no server, no
account system, and no network access by default. Observability is
built in: structured logging (allowlisted fields, text or JSON) on
every command including error paths, a `healthcheck`/`doctor` health
command (wired as the container HEALTHCHECK), `stats` plus
`metrics --prometheus` for metrics, and opt-in Sentry error tracking
that stays offline unless `SENTRY_DSN` is set. Every command can emit
JSON for scripting, and exit codes follow a strict contract:

- `0` — the command answered successfully.
- `1` — a negative or partial answer (for example, a booking conflict).
- `2` — unusable input or environment (bad arguments, missing database).

## Quick start

```bash
pip install .
kilnkeeper --db studio.db init
kilnkeeper --db studio.db member add --name "Ada Lovelace" --email ada@example.org --actor front-desk
kilnkeeper --db studio.db resource add --kind wheel --name "Wheel 1" --actor front-desk
kilnkeeper --db studio.db member list
```

Money is always handled as integer USD cents internally; amounts on the
command line are decimal strings such as `12.50`, and fractional cents are
refused rather than rounded.

### Container

There is no server to run; the container is just the CLI with the
database on a named volume:

```bash
docker compose run --rm kilnkeeper init
docker compose run --rm kilnkeeper member list
```

A devcontainer definition is included for editor-based development.

## Commands

Every command accepts `--db PATH` and `--json` before the command name.
Mutations require `--actor NAME`, recorded in the audit trail. Logging
flags (`--verbose`, `--quiet`, `--log-level`, `--log-format`,
`--log-file`) and the `KILNKEEPER_*` environment variables are
documented in the command reference; a healthy run is silent.

- `init` — create the database.
- `doctor` — read-only health report (integrity, schema, stranded
  pieces); exit 1 when anything needs attention.
- `stats` — read-only studio metrics over a window.
- `member add|list|show|status` — studio members.
- `resource add|list` — wheels, kilns, shelves, tables, rooms.
- `booking create|list|show|cancel|complete` — conflict-checked bookings.
- `waitlist join|list|show|claim|decline|cancel|sweep|promote` —
  offer-and-claim queue for full resources; freed capacity is offered
  to the first fitting entry and held for its claim window.
- `series create|list|show|skip|move|cancel` — weekly recurring
  bookings in a named timezone, materialised as real bookings with
  per-occurrence exceptions.
- `piece create|list|show|transition|history|counts` — clay piece lifecycle.
- `program create|list` — bisque and glaze firing programs.
- `load plan|list|show|items|add-piece|remove-piece|start|cool|unload|cancel`
  — kiln loads and the pieces inside them.
- `billing charge|adjust|pay|balance|statement|charges|payments|void-charge|void-payment`
  — member ledger. Booking prices, cancellation fees and firing fees are
  charged automatically; balances are charges minus payments.
- `plan add|list|retire` — membership plan templates (price, term,
  included wheel minutes and firing units, freeze allowance, grace
  days).
- `membership sell|renew|show|list|freeze|unfreeze|change-plan|cancel|allowance`
  — membership periods. Wheel bookings and kiln load items draw on the
  included allowance first and only the remainder is charged; freezes
  pause coverage and extend the period; coverage continues through
  the grace days after the term; plan changes and cancellations
  refund the unelapsed term pro rata.
- `material add|list|purchase|adjust|waste|retire|stock` — glaze
  materials with a milligram stock ledger and weighted-average valuation;
  `material list --low-stock` reports reorder needs with days of cover.
- `glaze recipe-add|recipe-revise|recipe-list|mix|batch-list|batch-show|batch-water|batch-adjust|batch-waste|batch-discard|batch-extend-expiry|apply|applications|void-application`
  — versioned glaze recipes in exact basis points, batches mixed
  atomically from material stock, a derived batch volume ledger, and
  applications to bisque-fired pieces with per-piece cost tracking
  (`piece cost`). Recipes may charge members cost plus a markup.
- `import members|pieces` / `export members|pieces` — CSV/JSON
  transfer with per-row reports, savepoint isolation, atomic and
  dry-run modes, duplicate policies, and round-trippable exports.
  Bookings and billing are deliberately not importable.
- `backup create|verify|restore` — checksum-manifest snapshots via
  the SQLite online backup API, read-only verification, and restore
  with a verified pre-restore safety backup.
- `report utilisation|revenue|pieces|kilns|members|procurement|open-orders|reorder|commissions|gift-cards|promos|exhibitions|shift-coverage|firing-queue|notifications|storage|tools|payment-plans`
  — read-only reports over a half-open period: utilisation with
  no-show/buffer separation, charged beside collected revenue, piece
  aging with a stale-pickup list, kiln fill/outcomes/fees, member
  activity with an inactive follow-up list, supplier spend with
  variance, open orders, and reorder needs net of stock on order.
- `instructor add|list|show|status|pay|void-pay|statement` — class
  instructors and per-session pay.
- `course add|list|show|retire|update` — course templates with
  snapshot terms for scheduled cohorts.
- `class schedule|list|show|roster|cancel|enrol|enrolments|withdraw|attendance|clay-issue|session-list|session-complete|session-cancel|session-move|session-makeup`
  — cohorts with materialised sessions holding explicit room/wheel
  allocations, enrolment fees and prorated refunds, FIFO waitlist
  promotion, attendance and included-clay issues.
- `product add|list|show|retire|receive|adjust`,
  `listing add|list|show|withdraw`,
  `shop sell|sales|sale|void|return|payouts|payout-pay` — retail
  and consignment: countable and material-linked stock, atomic
  sales with sequential receipts, discount/tax snapshots, same-day
  voids, cent-exact partial returns and maker payouts.
- `kiln profile|health|service|service-list` — element maintenance:
  wear derived from unloaded loads, due-soon/overdue status, overdue
  kilns refuse loads without a reasoned override.
- `supplier add|list|show|update|deactivate|reactivate|quote|quotes|prices`,
  `po create|list|show|update|add-line|remove-line|place|cancel|cancel-line|receive|close-short|receipts`
  — procurement: suppliers with append-only price quotes, purchase
  orders with quote-snapshot expected costs, atomic partial receiving
  into the stock ledger at actual cost, over-receipt guards, and
  price history with variance.
- `commission create|list|show|update|accept|start|pay|money|pay-refund|milestone-add|milestones|milestone-complete|milestone-waive|link-piece|unlink-piece|pieces|ready|deliver|cancel`
  — custom orders: quoted terms freeze at acceptance, deposit and
  milestone charges, idempotent client payments, piece links, and
  cancellation settlement with refund payout.
- `gift issue|balance|show|list|events|liability|freeze|unfreeze|void|replace|reload|expire-sweep|redeem|reverse`
  — stored-value gift cards: bearer code shown once and hashed at
  rest, signed balance ledger, liability reporting, redemption into
  member billing.
- `promo add|list|show|pause|resume|retire|check` — coded and
  automatic promotion rules with stacking groups, caps, usage
  limits and read-only price checks.
- `exhibition create|list|show|open|close|cancel|entry-add|entry-list|entry-accept|entry-reject|entry-withdraw|entry-return|entry-judge|entry-sell|sales|pay-maker`
  — shows that reserve a room window against bookings and classes,
  finished-piece entries with entry fees, ranked awards, and sales
  off the wall with the studio commission split.
- `staff add|list|show|status|shift-schedule|shift-list|shift-complete|shift-cancel|shift-no-show|timesheet|pay-timesheet`
  — staff roles and rates, overlap-free shifts, kiln-duty coverage
  gaps, and timesheets that pay each completed shift once.
- `queue enqueue|list|show|cancel|sweep|suggest|eta` — firing queue
  for pieces waiting on a kiln: priority with aging, rush fees
  charged at unload, greedy fit-skip load suggestions with skipped
  reasons, and labelled ETA estimates. Suggestions never create or
  fill a load; a human runs the printed commands.
- `notify template|prefs|generate|enqueue|list|show|export|import-results|mark-sent|mark-failed|requeue|cancel`
  — notification outbox: templated messages are generated
  idempotently, exported to a `0600` file for the studio's own mail
  tool, and outcomes are imported back. Kilnkeeper never sends
  anything itself; opt-outs are honoured and audit detail carries
  no recipients or bodies.
- `storage unit-add|unit-list|unit-show|unit-status|unit-reprice|assign|assignments|assignment-show|renew|release|overdue|assess-overdue`
  — locker, shelf and cubby rentals with snapshotted fees and
  deposits, whole-month release credits, and overdue assessment that
  charges each span once.
- `tool add|list|show|status|checkout|loan-list|loan-show|extend|return|lost|found`
  — tool library with gross deposit accounting, overdue and damage
  fees capped at replacement value, and lost/found settlement.
- `payment-plan create|show|list|pay|sweep|waive-fee|cancel` —
  instalment plans over existing balances: exact-sum schedules,
  oldest-first allocation, capped once-only late fees, default and
  cure, and a daily sweep.

Run `kilnkeeper <command> --help` for the flags of any command. Booking
and load windows are ISO-8601 datetimes with a timezone, for example
`2027-03-02T10:00:00Z`.

## Documentation

- [Operator guide](docs/operator-guide.md) — a first week at the desk,
  in workflow order.
- [Command reference](docs/command-reference.md) — every leaf command,
  its flags, rules and error codes.
- [Library API](docs/library-api.md) — using Kilnkeeper from Python.
- [Architecture](docs/architecture.md) — layering, transactions,
  ledgers, and the deliberate no-server/no-telemetry decisions.
- [Runbook](docs/runbook.md) — backup, restore, upgrade and incident
  handling at the studio desk.
- [Contributing](CONTRIBUTING.md) — setup, the quality gate, and
  commit/release conventions.
- [Security](SECURITY.md) — the local threat model.
- [FAQ](docs/faq.md) — sending, queue order, balances and retries.
- [Troubleshooting](docs/troubleshooting.md) — doctor first, then
  the common stuck states and what unwinds them.

## Development

```bash
pip install -e .
pytest
ruff check .
ruff format --check .
mypy
```

The dev toolchain is pinned in `uv.lock`; CI installs from the lockfile
only. The runtime itself has no third-party dependencies.

## Licence

MIT. See [LICENSE](LICENSE).
