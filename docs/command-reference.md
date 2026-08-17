# Command reference

Every leaf command, grouped by area. `kilnkeeper <command> --help` and
`kilnkeeper <command> <subcommand> --help` print the authoritative flag
list; this document explains what each command does and the rules behind
it. There are 75 leaf commands including `init`.

## Global form

```text
kilnkeeper [--db PATH] [--json] <command> [<subcommand>] [arguments]
kilnkeeper --version
```

- `--db PATH` — studio database file (default `kilnkeeper.db`, or
  `$KILNKEEPER_DB`). It must exist for every command except `init`,
  which creates it (mode `0600`) and migrates it to the current schema.
- `--json` — emit JSON instead of text. Errors are emitted as
  `{"error": {"code": ..., "message": ..., "details": {...}}}` on stderr.
- `--log-level LEVEL`, `--log-format text|json`, `--log-file PATH`,
  `--verbose` (INFO), `--quiet` (ERROR) — structured logs to stderr or
  a file; stdout is never polluted and a healthy run at the default
  `WARNING` level is silent. Environment equivalents:
  `KILNKEEPER_LOG_LEVEL`, `KILNKEEPER_LOG_FORMAT`,
  `KILNKEEPER_LOG_FILE`. Flags beat environment beat defaults;
  conflicting verbosity flags are refused. Log lines carry only
  allowlisted fields (command, actor, action, entity, ids, error code,
  duration) — never member details or amounts.
- `--actor NAME` — required on every mutation, recorded in the audit
  trail. Attribution, not authentication (see `SECURITY.md`).
- List commands accept `--limit N --offset N`. Output is bounded by
  default (200 rows, at most 1000) so a long history is paged through
  explicitly instead of loaded whole.
- Money arguments are decimal strings (`12.50`); fractional cents are
  refused. Weights are decimal grams; fractional milligrams are refused.
  Datetimes are ISO-8601 with a timezone (`2027-03-02T10:00:00Z`); naive
  datetimes are refused. Windows are half-open: a booking ending at
  12:00 and another starting at 12:00 do not conflict.

## Exit codes and error codes

| Exit | Meaning | Error codes |
|---|---|---|
| 0 | Answered | — |
| 1 | Negative or partial answer | `conflict`, `not_found`, `invalid_state_transition`, `insufficient_stock`, `insufficient_allowance` |
| 2 | Unusable input or environment | `validation_error`, `unknown_field`, `environment_error`, argument-parsing failures |

## `init`

Create the database if it does not exist and migrate it to the current
schema. Safe to run again; reports the schema version.

## `doctor`

`kilnkeeper doctor [--stale-days N]` (alias `healthcheck`, used by
the container HEALTHCHECK) — read-only health report:
integrity and foreign-key checks, schema version (pending migrations
are a warning, a newer-than-code schema a failure), journal mode, file
permissions and size, table counts, stale loads/bookings, stranded
queued pieces, balance sanity, and the audit trail. Doctor never
migrates, repairs, or writes. Exit 0 when all checks pass, 1 when any
check warns or fails, 2 when the database is missing or unreadable.

## `stats`

`kilnkeeper stats [--from DATE] [--to DATE] [--as-of INSTANT]` —
read-only studio metrics over a half-open window (default: the last
30 days ending at `--as-of` or now): members, pieces, bookings, kiln
loads and outcomes, billing, and resources. Ratios are integer basis
points, `null` when the denominator is zero. There is deliberately no
utilisation percentage — opening hours are not modelled — and no
per-member figures.

## `metrics`

`kilnkeeper metrics --prometheus` — the stats numbers as Prometheus
text exposition (gauges, closed-vocabulary labels only, no member
data) for a studio that already scrapes Prometheus. It renders text
and exits; it opens no socket and runs no server.

## `member`

- `member add --name NAME --email EMAIL [--phone PHONE] --actor ACTOR` —
  add a member. Email is unique and stored lower-cased; a duplicate is a
  `conflict` naming the existing member id.
- `member list [--status active|paused|left] [--search TEXT]` — list
  members, optionally filtered; search matches name or email literally
  (LIKE wildcards in the input are escaped).
- `member show MEMBER_ID` — one member.
- `member status MEMBER_ID STATUS --actor ACTOR` — set
  `active`/`paused`/`left`. Members are never deleted; leaving is a
  status, so history keeps pointing at them.

## `resource`

- `resource add --kind wheel|kiln|shelf|table|room --name NAME
  [--capacity N] [--max-temp-c N] [--hourly-rate AMOUNT]
  [--setup-minutes N] [--cleanup-minutes N] --actor ACTOR` — a wheel
  seats exactly one; a kiln must declare its maximum temperature and
  only kilns may; names are unique per kind.
- `resource list [--kind KIND] [--status STATUS]` — list resources.

Resource status changes and maintenance windows exist in the domain but
have no CLI commands yet.

## `booking`

- `booking create --member ID --resource ID --start ISO --end ISO
  [--quantity N] [--request-id ID] [--promo CODE ...]
  [--gift-card CODE] --actor ACTOR` — conflict-checked
  reservation; `--request-id` makes retries replay the same booking. The
  member must be active, the resource in service; setup/cleanup buffers
  widen the window; capacity is peak concurrency, not a sum;
  maintenance blocks the buffered window; a member cannot hold two
  hands-on bookings (wheel/table/room) at once. Price is the hourly
  rate prorated per minute; membership allowance covers first and only
  the remainder is charged; promos then reduce the remainder and a
  gift card may tender the net price in full. The payload carries
  gross price, covered minutes, promo discount and net price.
  Cancelling releases promo applications and reverses gift tender,
  re-applying it to any late fee.
- `booking list [--member ID] [--resource ID] [--status STATUS]` —
  list bookings.
- `booking show BOOKING_ID` — one booking.
- `booking cancel BOOKING_ID --actor ACTOR` — cancel a confirmed
  booking. The price charge is voided; cancelling inside 24 hours of
  the start keeps a 50% fee on the net price. Covered allowance is
  released on an early cancel and forfeited on a late one.
- `booking complete BOOKING_ID [--no-show] --actor ACTOR` — mark a
  confirmed booking completed or no-show (no-show forfeits allowance).
  Cancelling or early-completing a future booking offers the freed
  capacity to the waitlist in the same transaction.

## `waitlist`

Offer-and-claim queue for full resources. Promotion offers the slot to
the first fitting entry (FIFO with fit-skipping, recorded in the audit
log) and holds its quantity against capacity for a 4-hour claim window
capped at the window start. There are no notifications: offered
entries surface via `waitlist list --status offered` and the desk
contacts the member. Queue `position` is indicative, not a promise,
because fit-skipping may offer a later entry first.

- `waitlist join --member ID --resource ID --start ISO --end ISO
  [--quantity N] [--expires ISO] --actor ACTOR` — join only when the
  booking is blocked by capacity or maintenance; if capacity is
  available the join is refused (exit 1) and the member should book
  directly. One live entry per member/resource/window/quantity.
- `waitlist list [--member ID] [--resource ID] [--status STATUS]` —
  list entries with indicative queue positions.
- `waitlist show ENTRY_ID` — one entry.
- `waitlist claim ENTRY_ID --actor ACTOR` — claim an offer; every
  booking rule is re-validated and the booking and charge are created
  exactly once. A failed claim returns the entry to waiting.
- `waitlist decline ENTRY_ID --actor ACTOR` — decline an offer; the
  slot is re-offered immediately.
- `waitlist cancel ENTRY_ID --actor ACTOR` — cancel a waiting or
  offered entry.
- `waitlist sweep [--resource ID] --actor ACTOR` — expire stale
  waiting/offered entries and re-offer freed holds. Idempotent.
- `waitlist promote --resource ID --actor ACTOR` — run a promotion
  scan manually; returns the entries offered.

## `series`

Weekly recurring bookings. Every occurrence is a real booking created
through the normal rules in a named IANA timezone, so wall-clock time
survives daylight-saving changes; a nonexistent local time is refused
with its date. Creation is all-or-nothing unless `--allow-partial` is
given, in which case skipped dates are reported, recorded as skip
exceptions, and the command exits 1.

- `series create --member ID --resource ID --start ISO --end ISO
  --timezone ZONE (--count N | --until DATE) [--interval-weeks N]
  [--quantity N] [--request-id KEY] [--allow-partial] --actor ACTOR` —
  create 1–52 occurrences every 1–4 weeks. A repeated `--request-id`
  with the same parameters returns the existing series.
- `series list [--member ID] [--resource ID] [--status STATUS]` —
  list series; an active series with no future occurrence reads as
  `completed`.
- `series show SERIES_ID` — the series with its occurrence bookings
  and exceptions.
- `series skip SERIES_ID --date DATE [--waive-fee] --actor ACTOR` —
  skip one occurrence under the normal cancellation-fee policy.
  Cancelling an occurrence booking directly records the same skip.
- `series move SERIES_ID --date DATE --start ISO --end ISO
  --actor ACTOR` — move one future occurrence fee-free; if the
  replacement cannot be created, nothing changes.
- `series cancel SERIES_ID [--waive-fees] --actor ACTOR` — cancel
  future confirmed occurrences; history and charges stay intact.

## `piece`

- `piece create --member ID --title TITLE --clay-body BODY
  --weight-grams N [--shelf-units N] [--shelf ID] --actor ACTOR` —
  register a newly thrown piece.
- `piece list [--member ID] [--state STATE]` — list pieces.
- `piece show PIECE_ID` — one piece.
- `piece transition PIECE_ID STATE [--note TEXT] --actor ACTOR` — move
  along the lifecycle: `thrown → drying → trimmed → bisque_queued →
  bisque_fired → glazing → glaze_queued → glaze_fired → ready →
  picked_up`, with `cracked`/`discarded` exits. Illegal moves are
  `invalid_state_transition` with the allowed next states. A piece
  inside a kiln load cannot be moved by hand.
- `piece history PIECE_ID` — every state change with actor and note.
- `piece counts` — pieces per lifecycle state.
- `piece cost PIECE_ID` — glaze cost, glaze charged, and gross/net
  firing fees for one piece.

## `program`

- `program create --name NAME --kind bisque|glaze --target-temp-c N
  --ramp-c-per-hour N [--hold-minutes N] [--cool-minutes N]
  [--fee-per-unit AMOUNT] --actor ACTOR` — a firing program; duration
  is derived from ramp, hold and cooling.
- `program list [--kind KIND]` — list programs.

## `load`

- `load plan --kiln ID --program ID --start ISO --end ISO
  [--maintenance-override REASON] --actor ACTOR` — plan a kiln load.
  The program's target temperature must not exceed the kiln's rating,
  the window must fit the program, and the kiln must be free (other
  loads, bookings and maintenance included). A kiln overdue for
  element service refuses unless an override reason is recorded.
- `load list [--kiln ID] [--state STATE]` — list loads with item counts
  and used shelf units.
- `load show LOAD_ID` / `load items LOAD_ID` — one load / its pieces.
- `load add-piece LOAD_ID PIECE_ID --actor ACTOR` — add a piece in the
  state the program accepts (`trimmed` for bisque, `glazing` for
  glaze); capacity is shelf units; firing allowance is reserved and
  the net fee computed here.
- `load remove-piece LOAD_ID PIECE_ID --actor ACTOR` — remove a piece
  from a planned load, releasing its allowance.
- `load start LOAD_ID [--maintenance-override REASON] --actor ACTOR`
  — start firing (empty loads and overdue kilns without an override
  are refused). `load cool LOAD_ID --actor ACTOR` — move to cooling.
- `load unload LOAD_ID [--outcome PIECE_ID=ok|cracked|melted|underfired
  ...] --actor ACTOR` — unload a cooled kiln: pieces move to their
  fired state (or `cracked`), net firing fees are charged to owners.
- `load cancel LOAD_ID --actor ACTOR` — cancel a planned load, handing
  every piece back to its pre-queue state and releasing allowance.

## `billing`

- `billing charge --member ID --amount AMOUNT --description TEXT
  --actor ACTOR` — manual charge.
- `billing adjust --member ID --amount ±AMOUNT --description TEXT
  --actor ACTOR` — signed adjustment (the only negative charge kind).
- `billing pay --member ID --amount AMOUNT
  [--method cash|card|transfer|other] [--reference TEXT] --actor
  ACTOR` — record a payment.
- `billing balance MEMBER_ID` — charges minus payments, voided excluded.
- `billing statement MEMBER_ID` — chronological ledger with running
  balance.
- `billing charges MEMBER_ID [--include-voided]` /
  `billing payments MEMBER_ID [--include-voided]` — ledger entries.
- `billing void-charge ID --reason TEXT --actor ACTOR` /
  `billing void-payment ID --reason TEXT --actor ACTOR` — void with a
  reason; entries are never deleted.

Booking prices, cancellation fees, firing fees, membership fees and
glaze markup charges are raised automatically as sourced charges, so a
retried operation never bills twice.

## `plan` and `membership`

- `plan add --name NAME --price AMOUNT --period-days N
  [--wheel-minutes N] [--firing-units N] [--max-freeze-days N]
  [--grace-days N] --actor ACTOR` — a plan template. Terms are
  snapshotted into each sold period, so editing plans never rewrites
  what a member bought.
- `plan list [--status STATUS]` / `plan retire PLAN_ID --actor ACTOR`.
- `membership sell --member ID --plan ID [--starts-at ISO]
  [--promo CODE ...] [--gift-card CODE] --actor ACTOR` — sell a
  period: net fee charged (list price and promo discount snapshotted),
  allowance granted unchanged. Overlapping
  periods and members who have left are refused.
- `membership renew --member ID [--plan ID] [--starts-at ISO] --actor
  ACTOR` — renew from the previous period's end.
- `membership show --member ID [--at ISO]` — the period covering an
  instant, with remaining allowance. After the term ends, coverage
  continues through the plan's grace days; the report then carries
  `in_grace: true` and counts days left to the grace end.
- `membership list [--member ID] [--expiring-within-days N]` — periods.
- `membership freeze PERIOD_ID --from ISO --to ISO --reason TEXT
  --actor ACTOR` — pause coverage and extend the end by the frozen
  length, capped by the plan. The window must start in the future,
  lie inside the period, and contain no covered usage.
- `membership unfreeze PERIOD_ID --actor ACTOR` — lift a freeze early;
  the end re-truncates.
- `membership change-plan PERIOD_ID --plan ID [--at ISO] --actor
  ACTOR` — truncate the old period, refund the unelapsed term, start
  the new plan, carry unused allowance capped at the new grant.
- `membership cancel PERIOD_ID --reason TEXT [--at ISO] --actor
  ACTOR` — cancel with a prorated refund reduced by excess allowance
  consumption, floored at zero.
- `membership allowance PERIOD_ID` — the allowance ledger and balances.

Cancel and change-plan are refused while future covered bookings or
load items exist; cancel or move those first.

## `material`

- `material add --name NAME [--reorder-grams G] [--hazard HAZARD]
  [--food-safe-blocker] --actor ACTOR` — lead/cadmium hazards imply the
  food-safe blocker.
- `material list [--status STATUS] [--low-stock]` — list materials, or
  the low-stock report (balance, threshold, days of cover).
- `material purchase ID --grams G --cost AMOUNT --actor ACTOR` —
  record stock in at a total cost; valuation is weighted average.
- `material adjust ID --grams ±G --note TEXT --actor ACTOR` —
  stocktake correction; never below zero.
- `material waste ID --grams G --note TEXT --actor ACTOR` — write off
  spilled/contaminated stock.
- `material retire ID --actor ACTOR` — retire a material (existing
  recipes and batches are unaffected).
- `material stock ID` — balance, inventory value and movements.

## `glaze`

- `glaze recipe-add --name NAME --ingredient MATERIAL_ID:BASIS_POINTS
  [--ingredient MATERIAL_ID:BASIS_POINTS:addition ...] [--cone-min C]
  [--cone-max C] [--surface gloss|satin|matte|crystalline]
  [--food-safe] [--charge-markup-percent N] [--notes TEXT] --actor
  ACTOR` — base ingredients must sum to exactly 10000 basis points;
  additions are over-and-above. A food-safe recipe cannot contain
  blocker materials.
- `glaze recipe-revise RECIPE_ID --ingredient ... [options] --actor
  ACTOR` — create the next version; the old version is untouched and
  only the latest version can be revised. Absent options inherit;
  `--cone-min ""`, `--surface ""`, `--notes ""`, `--no-food-safe` and
  `--charge-markup-percent 0` clear or downgrade explicitly. Cone
  values are Orton cones (`022`..`14`) and markup is capped at 1000%.
- `glaze recipe-list [--name NAME] [--latest-only]` — list recipes
  with ingredients.
- `glaze mix RECIPE_ID --dry-grams G --volume-ml N [--water-ml N]
  [--specific-gravity 1.450] [--expires-on DATE] [--request-id KEY]
  [--allow-superseded] [--allow-retired-materials] --actor ACTOR` —
  mix a batch: exact milligram allocation (a batch too small for
  every ingredient is refused), all ingredients pre-checked, stock
  consumed atomically, batch cost recorded. Superseded recipe
  versions and retired materials need their explicit audited flags;
  expiry cannot be in the past; `--request-id` makes a retry return
  the same batch instead of mixing twice.
- `glaze batch-list [--status active|depleted|discarded]` /
  `glaze batch-show BATCH_ID` — batches; show includes volume events.
- `glaze batch-water BATCH_ID --ml N [--specific-gravity S]
  [--note TEXT] --actor ACTOR` — top up with water.
- `glaze batch-adjust BATCH_ID --measured-ml N --note TEXT --actor
  ACTOR` — correct the ledger to a measured volume.
- `glaze batch-waste BATCH_ID --ml N --note TEXT --actor ACTOR` —
  write off spilled/contaminated glaze.
- `glaze batch-discard BATCH_ID --reason TEXT --actor ACTOR` —
  discard, writing off the remainder.
- `glaze batch-extend-expiry BATCH_ID --expires-on DATE --note TEXT
  --actor ACTOR` — extend expiry with the reason on record.
- `glaze apply --piece ID --batch ID --ml N [--coats N]
  [--method dip|pour|brush|spray] [--request-id KEY] --actor ACTOR` —
  apply glaze to bisque-fired ware; first application moves the piece
  to `glazing`. `--ml` is the total volume across all coats; coats
  are recorded for the studio log. Expired or short batches are
  refused. Application cost is allocated cumulatively against batch
  cost, so diluting a batch lowers later cost per millilitre, total
  cost never exceeds batch cost, and many tiny applications sum to
  the true cost. Recipes with a markup charge the piece owner cost
  plus markup, including owners who have left (settle-up work).
  `--request-id` makes a retry return the same application.
- `glaze applications [--piece ID] [--batch ID] [--include-voided]` —
  list applications.
- `glaze void-application ID --reason TEXT --actor ACTOR` — void a
  mis-recorded application before the piece is queued; its charge is
  voided, volume is not returned to the bucket, and voiding the last
  live application returns the piece to `bisque_fired`.

## `import`

- `import members --file PATH [--format csv|json] [--atomic]
  [--on-duplicate error|skip|update] [--dry-run] --actor ACTOR` —
  import members (`name`, `email` required; `phone`, `status`,
  `joined_on`, `notes` optional). Rows are applied through the normal
  member rules with a savepoint per row: a bad row is reported with
  its row number (JSON: 1-based data row; CSV: physical line) and the
  rest still land, exiting 1. `--atomic` rolls the whole file back if
  any row fails; `--dry-run` validates everything and writes nothing.
  Duplicate emails error by default, or are skipped/updated with
  `--on-duplicate` (update never changes email or `joined_on`).
- `import pieces --file PATH [--format csv|json] [--atomic]
  [--on-duplicate error|skip|allow] [--dry-run] --actor ACTOR` —
  import pieces (`member_email`, `title`, `clay_body`, `weight_grams`
  required; `shelf_units`, `state`, `shelf` optional, shelf as
  `shelf:Name`). A piece imported in a later state gets one honest
  `NULL -> state` history event noted `imported`, not a fabricated
  walk through earlier states. Pieces have no natural key, so an
  exact match on every imported field is a duplicate: it errors by
  default, is skipped with `--on-duplicate skip`, and is created
  anyway only with `--on-duplicate allow`.

- `import staff --file PATH [--format csv|json] [--atomic]
  [--on-duplicate error|skip|update] [--dry-run] --actor ACTOR` —
  import staff (`name`, `role`, `hourly_rate_cents` required;
  `status`, `member_email` optional, linking to an existing member).
  A duplicate is the same name and role: it errors by default, is
  skipped, or has its rate and status updated. Existing shifts keep
  their rate snapshot either way.

Bookings and billing are deliberately not importable; importing money
history or capacity claims from a spreadsheet is how ledgers corrupt.
Exported-only fields (`id`, `created_at`, `updated_at`) are ignored
and reported per row; any other unknown field is a loud row error.
Malformed files, bad headers and wrong format/version are file-level
errors (exit 2, nothing imported). Files are capped at 10,000 rows.

## `export`

- `export members --out PATH|- [--format csv|json] [--force]
  --actor ACTOR` — export members in email order.
- `export pieces --out PATH|- [--format csv|json] [--force]
  --actor ACTOR` — export pieces by member email, then id.
- `export staff --out PATH|- [--format csv|json] [--force]
  --actor ACTOR` — export staff by name and role, with the linked
  member's email when there is one.

Format is inferred from the extension when `--format` is omitted.
Existing files are not overwritten without `--force`; files are
written `0600` via a same-directory temp file and atomic rename.
`--out -` writes the export itself to stdout and cannot be combined
with the global `--json`. CSV cells that could execute as spreadsheet
formulas are prefixed with `'` and import strips that prefix back
off, so export → import → export round-trips. Exports are audited
with kind, row count and destination basename only.

## `backup`

- `backup create --out PATH [--force] --actor ACTOR` — consistent
  snapshot of the `--db` database via the SQLite online backup API,
  plus `PATH.manifest.json` with size, SHA-256, schema version and
  per-table counts. The snapshot is verified before the manifest is
  written; files are `0600` and published by atomic rename. Existing
  destinations are refused without `--force`. Audited as
  `backup.created` with the destination basename.
- `backup verify PATH [--manifest PATH] [--no-manifest]` — read-only
  verification: manifest format, size, SHA-256, integrity check,
  foreign keys, migration contiguity, schema version and table
  counts. Any failure is exit 2 naming the failed check.
  `--no-manifest` checks the database only and reports the checksum
  as unverified. No actor: it mutates nothing.
- `backup restore PATH [--force] --actor ACTOR` — restore into the
  `--db` path. The backup is verified first (manifest required);
  a backup from a newer schema is refused. Restoring over a live
  database requires `--force` and first takes a verified safety
  backup beside it (`<db>.pre-restore-<timestamp>`); if the safety
  backup fails, nothing is touched. The swap is atomic, older
  schemas migrate after restore, and a `backup.restored` audit row
  is appended to the restored history. Nothing is ever deleted:
  source, safety backup and manifests all stay for the studio's own
  retention policy.

## `report`

Reports are read-only: no `--actor`, no audit rows, no migration on
open, safe to run from cron. Periods are half-open `[--from, --to)`;
a plain date means midnight UTC and `--to` is exclusive, so
`--from 2027-03-01 --to 2027-04-01` is March. The default period is
the last 30 days. Every payload echoes the report name, period and
generation time. An empty period is a successful zero answer.
Percentages are one-decimal; a zero denominator renders `null`
(no data), never `0.0`.

- `report utilisation [--from X] [--to Y] [--kind KIND]
  [--resource ID]` — per-resource booked unit-minutes (confirmed and
  completed, clipped to the period), no-show minutes separately,
  buffer minutes beside (not inside) booked time, available minutes
  net of maintenance, utilisation percent, and kiln load
  count/minutes shown beside bookings, never summed into them.
  Totals per kind included.
- `report revenue [--from X] [--to Y]
  [--group-by kind|month|kind-month]` — charged (non-voided charges,
  adjustments visible) beside collected (non-voided payments by
  method), never conflated; voided counts/amounts separately;
  outstanding is a point-in-time derived balance, labelled
  period-independent. Months are UTC months of `created_at`.
  Amounts are cents in JSON.
- `report pieces [--as-of ISO] [--member ID] [--stale-days N]
  [--limit N]` — per-state count and median/max days in state (from
  the latest piece event), aging buckets for non-terminal pieces,
  the stale-ready pickup list with member contact, and working
  pieces over 60 days. Lists are capped with totals always shown.
- `report kilns [--from X] [--to Y] [--kiln ID] [--program ID]` —
  per-kiln and per-program loads starting in the period: unloaded/
  cancelled counts, mean fill percent, pieces fired, outcome counts
  and rates over outcome-bearing items only, firing fee revenue
  (cross-checkable against `report revenue`'s firing kind), and mean
  scheduled duration versus program estimate. Scheduled windows
  only: Kilnkeeper records no actual firing times or energy use.
- `report members [--from X] [--to Y] [--inactive-days N]
  [--include-inactive] [--limit N]` — per-member bookings (count,
  minutes, by kind), pieces created/in progress, period charges and
  payments, current balance and last activity; plus the inactive
  list of active members with no activity in the window.
- `report procurement [--from X] [--to Y]` — actual receipt spend
  by supplier with expected cost and variance; ad-hoc purchases
  (no purchase order) reported separately.
- `report open-orders` — placed/partially-received orders with
  ordered vs received quantities and overdue flags.
- `report reorder` — materials at/below their reorder threshold,
  shortfall net of stock already on order, with the cheapest
  current quote as suggested source.
- `report exhibitions` — entries, sales, commission, fees.
- `report commissions` — open commission pipeline with overdue
  flags, balances due and unpaid refunds.
- `report gift-cards [--expiring-days N]` — outstanding liability,
  cards by status, ledger totals by kind, expiry horizon value.
- `report promos` — per-rule applications and discount from
  snapshots, maker/studio split, released count.
- `report notifications` — outbox counts by kind/status/channel,
  queued/exported age, repeated failures, delivery outcomes and
  opt-outs; no recipients or bodies.
- `report tools` — tool counts by status/category, open and overdue
  loans with accrued fees, deposits held, gross fees by source.
- `report storage` — unit counts by kind/status, active assignments,
  monthly fees and deposits held, assignments expiring within 30
  days, and overdue assignments with unassessed days.
- `report payment-plans` — plan counts by status, live plans,
  outstanding instalment total, overdue instalments past grace, and
  late fees charged.
- `report firing-queue [--stale-days N] [--limit N]` — waiting
  entries/units by kind and status, oldest waiting with wait days,
  rush count and pending rush fees, oversize entries no in-service
  kiln can take, and head-of-queue concentration by member.

## `instructor`

- `instructor add --name NAME --email EMAIL [--member ID]
  [--hourly-pay AMOUNT] --actor ACTOR` — add an instructor (email is
  unique; the member link is optional).
- `instructor list [--status active|inactive]` — list instructors.
- `instructor show ID` — show one instructor.
- `instructor status ID active|inactive --actor ACTOR` — flip status;
  inactive instructors cannot be scheduled.
- `instructor pay --session ID [--amount AMOUNT] [--method M]
  [--reference TEXT] [--pay-cancelled] --actor ACTOR` — record pay for
  a completed session (default amount is the offering rate; a retry
  with the same amount returns the existing payment, a different
  amount conflicts; cancelled sessions pay only with `--pay-cancelled`).
- `instructor void-pay ID --reason TEXT --actor ACTOR` — void a payment.
- `instructor statement ID` — sessions taught, paid and unpaid totals.

## `course`

- `course add --title TITLE [--level LEVEL] [--sessions N]
  [--session-minutes N] [--capacity N] [--fee AMOUNT] [--clay-grams N]
  [--clay-material ID] [--firing-units N] --actor ACTOR` — add a
  course template. Included clay needs its material.
- `course list [--status active|retired] [--level LEVEL]` — list templates.
- `course show ID` — show one template.
- `course retire ID --actor ACTOR` — retire a template; scheduled
  offerings keep their snapshot terms.
- `course update ID [--title T] [--fee AMOUNT] [--capacity N]
  [--sessions N] [--session-minutes N] --actor ACTOR` — edit template
  terms for future offerings only.

## `class`

- `class schedule --course ID --instructor ID --room ID
  (--session START/END ... | --first-start ISO --timezone ZONE)
  [--wheels N | --resource ID ...] [--pay-per-session AMOUNT]
  --actor ACTOR` — schedule a cohort. Terms snapshot from the course;
  sessions materialise with explicit room/wheel/table allocations that
  count against booking capacity (kilns/shelves refused). Weekly
  scheduling keeps the same local time across DST.
- `class list [--status S] [--instructor ID] [--course ID]` — list offerings.
- `class show ID` — offering with its sessions and allocations.
- `class roster ID` — students with attendance counts, capacity, sessions.
- `class cancel ID --reason TEXT --actor ACTOR` — cancel the cohort:
  sessions cancelled, enrolled students refunded, waitlist cleared.
- `class enrol --offering ID --member ID [--waitlist]
  [--gift-card CODE] --actor ACTOR` —
  enrol (fee charged once at enrolment, or at promotion from the
  waitlist); full offerings refuse unless `--waitlist`.
- `class enrolments [--offering ID] [--member ID]` — list enrolments.
- `class withdraw ID --actor ACTOR` — withdraw with refund by sessions
  remaining; the waitlist head is promoted and charged.
- `class attendance --session ID --enrolment ID --mark MARK
  --actor ACTOR` — record present/late/absent/excused (idempotent for
  the same mark).
- `class clay-issue --enrolment ID --grams N [--session ID]
  --actor ACTOR` — issue included clay from material stock; overage
  is refused.
- `class session-list ID` — sessions of an offering.
- `class session-complete ID --actor ACTOR` — complete a session;
  completing the last one completes offering and enrolments.
- `class session-cancel ID --reason TEXT [--refund] --actor ACTOR` —
  cancel a session, releasing its resources; `--refund` returns that
  session's share of the fee to enrolled students.
- `class session-move ID --start ISO --end ISO --actor ACTOR` — move
  a session with full conflict re-checks.
- `class session-makeup ID --start ISO --end ISO --actor ACTOR` — add
  a makeup session with the offering's allocations.

## `product`

- `product add --sku SKU --name NAME [--price AMOUNT]
  [--description TEXT] [--material ID --material-mg-per-unit MG]
  --actor ACTOR` — create a product. Material-linked products (a
  clay bag) derive stock from the material ledger.
- `product list [--status S]` — products with stock units.
- `product show ID` — one product with stock.
- `product retire ID --actor ACTOR` — retire a product.
- `product receive ID --quantity N --actor ACTOR` — receive
  countable stock.
- `product adjust ID --quantity DELTA --reason TEXT [--waste]
  --actor ACTOR` — signed stock correction; never below zero.

## `listing`

- `listing add --piece ID --price AMOUNT [--commission-percent N]
  --actor ACTOR` — consign a ready piece; one active listing each.
- `listing list [--status S] [--member ID]` — consignment listings.
- `listing show ID` — one listing.
- `listing withdraw ID --actor ACTOR` — withdraw an unsold listing.

## `shop`

- `shop sell [--product ID:QTY ...] [--listing ID ...]
  [--member ID] [--pay METHOD | --on-account]
  [--promo CODE ...] [--gift-card CODE[:AMOUNT] ...]
  [--discount-percent N --discount-reason TEXT] [--tax-percent N]
  [--request-id ID] --actor ACTOR` — one atomic sale with a
  sequential receipt number. Promo, then manual discount, then tax.
  Gift cards tender first; the remainder is paid now or on account.
  Consignment manual discounts are shared with the maker; a
  studio-borne promo is not. `--request-id` makes retries replay.
- `shop sales [--status S] [--member ID]` — list sales.
- `shop sale [ID] [--receipt NUMBER]` — one sale with its items.
- `shop void ID --reason TEXT --actor ACTOR` — void a same-day
  sale, reversing stock, listings and unpaid payouts.
- `shop return ID --item ITEM_ID [--quantity N]
  [--refund-method METHOD] [--reason TEXT] --actor ACTOR` — return
  part of a sale; refund shares are cent-exact.
- `shop payouts [--member ID] [--status S]` — maker payouts.
- `shop payout-pay ID --method METHOD [--reference TEXT]
  --actor ACTOR` — pay a maker exactly once.

## `kiln`

- `kiln profile KILN_ID --interval-firings N [--warn-percent N]
  [--baseline-firings N] --actor ACTOR` — set the element service
  interval. Wear is derived from unloaded loads after the profile's
  baseline watermark; baseline firings record pre-existing wear.
- `kiln health [KILN_ID]` — element wear status per kiln:
  `unknown` (no profile), `ok`, `due_soon` or `overdue`, with raw
  and temperature-weighted firing counts.
- `kiln service KILN_ID --kind KIND [--notes TEXT] --actor ACTOR` —
  record service; an element change resets derived wear.
- `kiln service-list KILN_ID` — service history, newest first.

## `supplier`

- `supplier add --name NAME [--contact TEXT] [--email EMAIL]
  [--phone TEXT] [--lead-time-days N] [--payment-terms-days N]
  [--notes TEXT] --actor ACTOR` — create a supplier. Names are
  unique case-insensitively; suppliers are never deleted.
- `supplier list [--status S]` — suppliers by name.
- `supplier show ID` — one supplier.
- `supplier update ID [--name NAME] [--contact TEXT] [--email EMAIL]
  [--phone TEXT] [--lead-time-days N] [--payment-terms-days N]
  [--notes TEXT] --actor ACTOR` — update details.
- `supplier deactivate ID --actor ACTOR` — inactive suppliers take
  no new orders; existing orders can still receive goods.
- `supplier reactivate ID --actor ACTOR` — back to active.
- `supplier quote ID --material ID --price AMOUNT [--min-grams G]
  [--quoted-on DATE] [--expires-on DATE] [--note TEXT]
  --actor ACTOR` — append a price quote; `--price` is per kilogram.
  Quotes are history, never edited.
- `supplier quotes [--supplier ID] [--material ID]` — quote history.
- `supplier prices --material ID [--supplier ID]` — quote, expected
  and actual price points with change in basis points.

## `po`

- `po create --supplier ID [--expected-on DATE] [--notes TEXT]
  --actor ACTOR` — create a draft purchase order.
- `po list [--status S] [--supplier ID]` — purchase orders.
- `po show ID` — order with lines and expected/received totals.
- `po update ID [--expected-on DATE] [--clear-expected-on]
  [--notes TEXT] --actor ACTOR` — draft-only header edits.
- `po add-line ID --material ID --grams G [--price AMOUNT]
  [--note TEXT] --actor ACTOR` — add a draft line; expected price
  per kilogram defaults to the supplier's latest quote.
- `po remove-line ID LINE_ID --actor ACTOR` — remove a draft line.
- `po place ID --actor ACTOR` — place the order (needs lines, an
  active supplier and active materials).
- `po cancel ID --reason TEXT --actor ACTOR` — cancel the
  unreceived remainder; received stock stays.
- `po cancel-line ID LINE_ID --reason TEXT --actor ACTOR` — cancel
  one line's remainder.
- `po receive ID --line LINE_ID:GRAMS:COST [--line ...]
  [--request-id ID] [--allow-over-receipt] [--note TEXT]
  --actor ACTOR` — atomic goods receipt into stock at actual cost.
  Over-receipt needs the flag and a note; `--request-id` makes
  retries replay instead of double-receiving.
- `po close-short ID --reason TEXT --actor ACTOR` — accept a short
  delivery as final; the order closes as received.
- `po receipts ID` — goods receipts with their stock movements.

## `commission`

- `commission create --client ID --title TEXT --total AMOUNT
  [--quantity N] [--deposit-percent P] [--nonrefundable-percent P]
  [--cancellation-fee-percent P] [--due-on DATE] [--maker ID]
  [--clay-body TEXT] [--glaze-notes TEXT] [--notes TEXT]
  --actor ACTOR` — quote a custom commission.
- `commission list [--status S] [--client ID] [--maker ID]` —
  commissions, newest first.
- `commission show ID` — one commission.
- `commission update ID [--title TEXT] [--total AMOUNT]
  [--deposit-percent P] [--due-on DATE] [--clear-due-on]
  [--maker ID] [--notes TEXT] [--glaze-notes TEXT] --actor ACTOR` —
  price and terms freeze at acceptance.
- `commission accept ID --actor ACTOR` — accept the quote and charge
  the deposit.
- `commission start ID [--waive-deposit] [--waiver-reason TEXT]
  --actor ACTOR` — start work; the deposit must be paid or waived
  with a reason.
- `commission pay ID --amount AMOUNT [--method M] [--reference TEXT]
  [--request-id ID] [--gift-card CODE] --actor ACTOR` — record a
  client payment (gift tender replaces method/reference); the
  role (deposit/installment/final) is derived, and `--request-id`
  makes retries replay.
- `commission money ID` — billed, paid, balance due and any unpaid
  refund.
- `commission pay-refund ID [--method M] [--reference TEXT]
  --actor ACTOR` — pay out a cancellation refund once; the member
  credit is offset in the same transaction.
- `commission milestone-add ID --name TEXT [--amount AMOUNT]
  [--due-on DATE] [--note TEXT] --actor ACTOR` — staged work;
  deposit plus milestones may not exceed the total.
- `commission milestones ID` — milestones in sequence order.
- `commission milestone-complete ID MILESTONE_ID --actor ACTOR` —
  complete and charge; only once work has started.
- `commission milestone-waive ID MILESTONE_ID [--reason TEXT]
  --actor ACTOR` — waive a pending milestone; its amount falls into
  the final charge.
- `commission link-piece ID PIECE_ID [--role R] --actor ACTOR` —
  link a client-owned piece; one active commission per piece.
- `commission unlink-piece ID PIECE_ID --reason TEXT --actor ACTOR`.
- `commission pieces ID [--all]` — linked pieces, optionally with
  unlinked history.
- `commission ready ID [--allow-short] [--short-reason TEXT]
  --actor ACTOR` — milestones settled and enough ready pieces;
  charges the final balance so billed equals the total.
- `commission deliver ID [--allow-balance-due] [--note TEXT]
  --actor ACTOR` — balance settled (or audited override); ready
  pieces move to picked up.
- `commission cancel ID --reason TEXT [--disposition D]
  --actor ACTOR` — settlement: earned, refund due and per-piece
  disposition outcomes are reported.

## `gift`

- `gift issue --amount AMOUNT [--method cash|card|transfer|other|on_account|comp]
  [--purchaser ID] [--recipient ID] [--recipient-name TEXT]
  [--reference TEXT] [--note TEXT] [--expires-on DATE]
  [--request-id ID] --actor ACTOR` — issue stored value; the bearer
  code is shown once and stored only as a hash. Issuance is a
  liability, not revenue. Comp needs a note; on-account needs a
  purchaser and raises a `gift_card` charge.
- `gift balance CODE` — balance and effective status for a presented
  code. `gift show ID` is the staff-side view (last four only).
- `gift list [--status S]`, `gift events ID`, `gift liability` —
  cards, signed ledger events, outstanding liability.
- `gift freeze ID [--reason TEXT] --actor ACTOR`,
  `gift unfreeze ID --actor ACTOR`,
  `gift void ID --reason TEXT --actor ACTOR`,
  `gift replace ID --reason TEXT --actor ACTOR` — lifecycle; replace
  issues a new code for the balance and zeroes the old card.
- `gift reload ID --amount AMOUNT [--extend-days N] --actor ACTOR`,
  `gift expire-sweep --actor ACTOR` — top up; write off expired
  balances (idempotent).
- `gift adjust ID --amount SIGNED --note TEXT [--request-id ID]
  --actor ACTOR` — signed desk correction to a live card; the note
  is mandatory and dead cards cannot be adjusted back to life.
- `gift redeem CODE --member ID --amount AMOUNT --actor ACTOR` —
  redeem into member billing as a `gift_card` payment.
- `gift reverse PAYMENT_ID --reason TEXT --actor ACTOR` — reverse a
  redemption, restoring the card balance.

## `promo`

- `promo add --name TEXT [--code CODE] (--percent N | --amount AMOUNT)
  [--cap AMOUNT] [--min-subtotal AMOUNT] [--scope S]
  [--starts-on DATE] [--ends-on DATE] [--usage-limit N]
  [--per-member-limit N] [--stack-group TEXT] [--exclusive]
  [--no-manual] [--bearer studio|maker] [--includes-consignment]
  [--requires-membership] [--first-purchase-only]
  [--product ID ...] [--plan ID ...] [--resource-kind KIND ...]
  --actor ACTOR` — a coded or automatic price rule. Same stack
  group does not stack; exclusive suppresses all others.
- `promo list [--status S] [--scope S]`, `promo show ID`,
  `promo pause|resume|retire ID --actor ACTOR`.
- `promo check [--code CODE ...] [--scope S] --subtotal AMOUNT` —
  read-only quote; consumes no usage and reserves nothing.

## `exhibition`

- `exhibition create --name TEXT --room ID --starts ISO --ends ISO
  [--entry-fee AMOUNT] [--commission-percent N] [--max-entries N]
  --actor ACTOR` — a
  draft show; opening commits the room window against bookings,
  class sessions and other open shows.
- `exhibition list [--status S] [--room ID]`, `exhibition show ID`.
- `exhibition open|close ID --actor ACTOR`,
  `exhibition cancel ID --reason TEXT --actor ACTOR` — cancelling
  withdraws live entries and refunds accepted entry fees.
- `exhibition entry-add ID --piece ID --asking-price AMOUNT
  --actor ACTOR` — enter a finished piece (one live entry per piece).
- `exhibition entry-list ID [--status S]`.
- `exhibition entry-accept|entry-reject|entry-withdraw|entry-return
  ENTRY_ID --actor ACTOR` — acceptance charges the entry fee;
  withdrawing an accepted entry refunds it. At capacity,
  acceptance waitlists the entry (no fee) and a freed place
  promotes the head of the waitlist.
- `exhibition entry-judge ENTRY_ID --judge NAME --award TEXT
  [--rank N] [--replace] --actor ACTOR` — awards while the show is
  open; re-judging an awarded entry needs `--replace`, and a rank
  stays taken after its holder sells.
- `exhibition entry-sell ENTRY_ID [--method M] [--buyer ID]
  [--price AMOUNT] --actor ACTOR` — sell off the wall; the studio
  keeps its commission and owes the maker the rest.
- `exhibition sales [--payout-status owed|paid]`,
  `exhibition pay-maker SALE_ID [--method M] [--reference TEXT]
  --actor ACTOR`.

## `staff`

- `staff add --name TEXT --role desk|technician|instructor|manager
  --hourly-rate AMOUNT [--member ID] --actor ACTOR`.
- `staff list [--status S] [--role R]`, `staff show ID`,
  `staff status ID active|inactive --actor ACTOR`,
  `staff rate ID --hourly-rate AMOUNT --actor ACTOR` (existing shifts
  keep their snapshot).
- `staff shift-schedule STAFF_ID --starts ISO --ends ISO [--role R]
  [--notes TEXT] --actor ACTOR` — rate is snapshotted; overlapping
  live shifts for one person are refused.
- `staff shift-list [--staff ID] [--status S] [--role R]`.
- `staff shift-complete|shift-cancel|shift-no-show SHIFT_ID
  --actor ACTOR`.
- `staff shift-swap SHIFT_ID --to STAFF_ID --actor ACTOR` — hand a
  scheduled shift over; the rate re-snapshots to the receiver.
- `staff timesheet STAFF_ID` — completed shifts, earned and unpaid.
- `staff pay-timesheet STAFF_ID [--method M] [--reference TEXT]
  --actor ACTOR` — pays each unpaid completed shift once.
- `staff rota-add STAFF_ID --weekday N --starts HH:MM --ends HH:MM
  [--role R] --actor ACTOR`, `staff rota-list [--staff ID]`,
  `staff rota-run --week-start MONDAY [--staff ID] [--weeks N]
  --actor ACTOR` —
  weekly templates materialised into shifts; clashes are skipped
  and reported, so re-running a week is safe.
- `staff leave-add STAFF_ID --starts ISO --ends ISO [--reason TEXT]
  --actor ACTOR`, `staff leave-list [--staff ID]`,
  `staff leave-cancel ID --actor ACTOR` — unavailability blocks
  scheduling, swaps and rota materialisation.
- `report shift-coverage [--days N]` — live kiln loads with no
  technician shift overlapping.

## `queue`

The firing queue holds pieces waiting for a kiln load. A queued
piece keeps its input state (`trimmed` for bisque, `glazing` for
glaze); adding it to a planned load assigns its entry, removing it
or cancelling the load returns it to waiting with its place
preserved, and unloading fulfils it. Suggestions are read-only:
nothing is created, filled or reserved until a human runs the
printed load commands.

- `queue enqueue PIECE_ID --kind bisque|glaze [--program ID]
  [--kiln ID] [--priority low|normal|rush] [--rush-fee AMOUNT]
  [--not-before ISO] [--expires ISO] --actor ACTOR` — one live
  entry per piece; a rush fee needs rush priority and is charged
  at unload through the load item (membership allowance covers
  shelf units only, never the rush fee).
- `queue list [--kind K] [--status S] [--member ID]`,
  `queue show ENTRY_ID` — position is indicative, not a promise:
  fit-skip packing and preferences can fire a later entry first.
  Two weeks waiting lifts low/normal priority one step.
- `queue cancel ENTRY_ID [--reason TEXT] --actor ACTOR`,
  `queue sweep --actor ACTOR` — cancel a waiting entry; expire
  entries past their expiry (explicit, audited).
- `queue suggest --kiln ID --program ID [--start ISO] [--loads N]`
  — greedy fit-skip packing in queue order with skipped reasons,
  fill and a gross fee estimate; exit 1 when nothing fits. The
  window is a proposal: `load plan` re-checks it for real.
- `queue eta ENTRY_ID [--kiln ID] [--program ID]` — labelled
  estimate from the next-free kiln slot plus simulated packing of
  entries ahead; `eta_start` is null with a reason when no program
  or capable kiln is known.

## `notify`

The notifications outbox queues templated messages and exports them
for an external sender. Kilnkeeper sends nothing: export is not
sending, and `mark-sent` records the operator's assertion of what
the external sender reported. Rendered subject/body are snapshotted
at enqueue; later template edits never mutate queued mail. Audit
rows carry kind/channel/source only, never recipient or body.

- `notify template list`, `notify template show KIND
  [--channel email|sms]`, `notify template set KIND [--channel C]
  [--subject TEXT] --body TEXT --actor ACTOR`,
  `notify template reset KIND [--channel C] --actor ACTOR` —
  in-code defaults with per-kind/channel overrides. Placeholders
  are allowlisted plain `{name}` only. SMS has no default template.
- `notify prefs show MEMBER_ID`, `notify prefs set MEMBER_ID
  [--kind KIND|all] [--channel C|all] --opt-out|--opt-in
  --actor ACTOR` — resolution: exact, then kind, then channel,
  then all.
- `notify generate [--kind K] [--lead-hours N] [--within-days N]
  [--grace-days N] [--quiet-days N] [--min-balance AMOUNT]
  [--dry-run] [--actor ACTOR]` — explicit, idempotent scan for
  booking reminders, ready pieces, waitlist offers, expiring
  memberships and aged balances (billing has no due dates, so the
  balance message says "balance outstanding", never past due).
  Opted-out members are skipped and counted; stale queued rows
  cancel, stale exported rows are counted for the desk.
- `notify enqueue MEMBER_ID [--kind K] [--channel C]
  [--subject TEXT] [--body TEXT] --request-id KEY
  [--override-reason TEXT] --actor ACTOR` — manual message; the
  request-id is the idempotency key. Opted-out needs an override
  reason, which is audited.
- `notify list [--status S] [--kind K] [--member ID]`,
  `notify show ID` — outbox rows; show includes delivery history.
- `notify export --out PATH [--format csv|json] [--kind K]
  [--channel C] [--include-exported] [--force] --actor ACTOR` —
  0600 atomic file, write-then-stamp; re-export is safe and never
  marks sent. Treat exports like the database: they contain
  recipients and bodies.
- `notify import-results PATH --actor ACTOR` — external sender
  outcomes CSV (`dedupe_key,outcome,provider,provider_ref,error`),
  per-row isolation, idempotent re-import, exit 1 if any row
  errored.
- `notify mark-sent ID [--provider NAME] [--provider-ref REF]
  --actor ACTOR`, `notify mark-failed ID --error TEXT
  [--provider NAME] [--provider-ref REF] --actor ACTOR`,
  `notify requeue ID [--force] --actor ACTOR` (five attempts, then
  force), `notify cancel ID [--reason TEXT] --actor ACTOR`.

## `storage`

Locker, shelf and cubby rentals. Fees and deposits snapshot onto the
assignment; money moves through billing charges with source identities,
so retried commands never double-charge.

- `storage unit-add --code CODE --kind locker|shelf|cubby
  --monthly-fee AMOUNT [--deposit AMOUNT] [--location TEXT]
  [--size TEXT] [--notes TEXT] --actor ACTOR` — codes are unique
  case-insensitively and stored upper-case.
- `storage unit-list [--kind K] [--status S]`, `storage unit-show ID`.
- `storage unit-status ID --status active|damaged|retired --actor
  ACTOR` — refused while the unit is assigned.
- `storage unit-reprice ID --monthly-fee AMOUNT --deposit AMOUNT
  --actor ACTOR` — future assignments only; live ones keep their
  snapshot.
- `storage assign UNIT_ID --member ID [--starts DATE] --months N
  [--contents TEXT] --actor ACTOR` — charges the whole term plus the
  deposit up front. One live assignment per unit.
- `storage assignments [--member ID] [--unit ID] [--status S]`,
  `storage assignment-show ID`.
- `storage renew ID --months N --actor ACTOR` — extends from the
  current end date at the snapshotted fee.
- `storage release ID [--on DATE] [--damage-fee AMOUNT] [--note TEXT]
  --actor ACTOR` — before the start date this cancels and voids the
  charges; after it, whole unused months and the deposit (less any
  damage fee) are credited, and damage beyond the deposit is charged.
- `storage overdue [--as-of DATE]` — active assignments past their
  end date, with unassessed days.
- `storage assess-overdue ID [--through DATE] [--grace-days N]
  --actor ACTOR` — charges only the unassessed span at a thirtieth of
  the monthly fee per day, rounded up.

## `tool`

Tool library and equipment loans. Deposit accounting is gross: the
deposit is charged at checkout, overdue and damage are charged gross
at return, and the deposit is refunded gross as an adjustment.

- `tool add --code CODE --name TEXT --category C
  --replacement-value AMOUNT [--deposit AMOUNT]
  [--daily-overdue-fee AMOUNT] [--condition C] [--notes TEXT]
  --actor ACTOR` — a tool added damaged or broken starts out of
  service. Deposit must not exceed replacement value.
- `tool list [--category C] [--status S]`, `tool show ID`.
- `tool status ID available|out_of_service|retired [--condition C]
  [--note TEXT] --actor ACTOR` — returning a damaged tool to service
  requires recording the repair condition.
- `tool checkout ID --member ID [--due ISO] [--notes TEXT]
  --actor ACTOR` — seven days by default, thirty at most, five open
  loans per member, and no new loan while one is overdue.
- `tool loan-list [--tool ID] [--member ID] [--status S]`,
  `tool loan-show ID`.
- `tool extend ID --due ISO --actor ACTOR` — within thirty days of
  checkout; extending an overdue loan forgives the lateness.
- `tool return ID --condition C [--damage-fee AMOUNT] [--note TEXT]
  --actor ACTOR` — overdue is per started 24 hours, capped at
  replacement value; damage needs a note.
- `tool lost ID --reason TEXT --actor ACTOR` — charges replacement
  value and refunds the deposit gross.
- `tool found ID --condition C [--note TEXT] --actor ACTOR` — refunds
  the replacement charge; the tool goes out of service for inspection.

## `payment-plan`

Instalment plans schedule money a member already owes; they never
create principal. The ledger stays the source of truth, and the only
new money is a late fee charged through billing. One live plan per
member. Payments made with `payment-plan pay` allocate oldest first;
ordinary ledger payments do not allocate.

- `payment-plan create --member ID --instalments N
  --interval weekly|fortnightly|monthly --first-due DATE
  [--amount AMOUNT] [--down-payment AMOUNT] [--down-method M]
  [--grace-days N] [--late-fee-percent N] [--late-fee-cap AMOUNT]
  [--default-after N] --actor ACTOR` — defaults to the full balance;
  the remainder of an uneven split lands on the last instalment.
- `payment-plan show ID`, `payment-plan list [--member ID]
  [--status S]` — summary includes paid, outstanding, next due date
  and missed count.
- `payment-plan pay ID --amount AMOUNT [--method M]
  [--reference TEXT] --actor ACTOR` — overpayment stays unallocated
  on the ledger.
- `payment-plan sweep --actor ACTOR` — assesses each overdue
  instalment's late fee once (capped, never compounding, none once
  defaulted), defaults plans at the missed threshold, and completes
  settled plans. Safe to run daily.
- `payment-plan waive-fee INSTALMENT_ID --reason TEXT --actor ACTOR`
  — voids the fee charge; a paid fee is refunded by adjustment.
- `payment-plan cancel ID --reason TEXT --actor ACTOR` — cancels the
  schedule; assessed fees remain owed.
