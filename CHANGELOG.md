# Changelog

All notable changes to Kilnkeeper are recorded here. Versions follow
semantic versioning; the version in `kilnkeeper.__version__` is the single
source of truth and packaging reads it from there.

## Unreleased

## 0.52.0 — 2026-08-17 â€” 2026-12-27

- Payment plans: instalment schedules over existing balances with
  down payments, oldest-first allocation, capped late fees, sweep
  defaults, waivers, cancellation, report and doctor checks.

## 0.51.0 — 2026-07-10 â€” 2026-12-27

- Storage rentals: locker/shelf/cubby units, assignments with
  snapshotted fees and deposits, renewals, release credits, overdue
  assessment, report and doctor checks.
- Tool library: catalogue, checkout with borrowing blocks, extension,
  return settlement, lost write-off and found refund, report and
  doctor checks.
- EditorConfig matching the Ruff style.

## 0.50.0 — 2026-05-18 â€” 2026-12-27

- Stats payload labels its current-state sections.

## 0.49.0 — 2026-05-15 â€” 2026-12-27

- Supplier list pagination tests.

## 0.48.0 — 2026-05-11 â€” 2026-12-27

- Rush queue priority requires a rush fee.

## 0.47.0 — 2026-05-08 â€” 2026-12-27

- Fractional-second instants are refused instead of truncating.

## 0.46.0 — 2026-05-04 â€” 2026-12-27

- Pay-timesheet accepts a window; timesheet validates start < end.

## 0.45.0 — 2026-05-02 â€” 2026-12-27

- A member can be linked to at most one staff record.

## 0.44.0 — 2026-04-30 â€” 2026-12-27

- Exhibition duration capped at 90 days.

## 0.43.0 — 2026-04-27 â€” 2026-12-27

- Ended shifts cannot be swapped.

## 0.42.0 — 2026-04-24 â€” 2026-12-27

- Kiln coverage counts only active technicians; horizon days
  validated 1..366.

## 0.41.0 — 2026-04-21 â€” 2026-12-27

- Maintenance windows and open exhibitions refuse each other in
  both directions.

## 0.40.0 — 2026-04-17 â€” 2026-12-27

- Duplicate promo codes in one request are refused with a
  duplicate-specific message on booking, membership and shop paths.

## 0.39.0 — 2026-04-14 â€” 2026-12-27

- Actor validation rejects non-string values with a typed error.

## 0.38.0 — 2026-04-11 â€” 2026-12-27

- Payment amount/source validation tests.

## 0.37.0 — 2026-04-08 â€” 2026-12-27

- Troubleshooting guide linked from the README.

## 0.36.0 — 2026-04-03 â€” 2026-12-27

- Glaze coats capped at 10 (record-only field, sanity bound).

## 0.35.0 — 2026-03-31 â€” 2026-12-27

- Gift cards cannot be issued to or bought by members who left
  (comp exempt for the purchaser).

## 0.34.0 — 2026-03-29 â€” 2026-12-27

- Notification delivery cannot predate its schedule; class
  attendance cannot be recorded before the session starts; gift
  redemption request ids refuse reuse for a different member.

## 0.33.0 — 2026-03-24 â€” 2026-12-27

- Billing validates charge/payment source types against the known
  set and rejects non-integer or implausibly large amounts.
  Membership periods cannot start over 90 days in the past.

## 0.32.0 — 2026-03-19 â€” 2026-12-27

- Notification subject/body caps; member joined_on sanity; restore
  onto itself refused clearly; cracking/discarding a queued piece
  cancels its firing-queue entry; queue assign validates the load
  program kind against the entry kind.

## 0.31.0 — 2026-03-10 â€” 2026-12-27

- Audit fixes: membership charge cannot be voided (coverage would
  stay live); class promotion skips members who left; discarded
  glaze batch is terminal; booking complete/cancel time guards;
  piece creation refuses left members (import exempt) and caps
  weight/shelf units/title; frozen gift card cannot be adjusted;
  purchase-order expected_on and commission due_on not in the past;
  commission maker must be active and not the client.

## 0.30.0 — 2026-03-01 â€” 2026-12-27

- Final-stretch audit fixes: exhibition open refuses out-of-service
  rooms and offered waitlist holds; report fees net of refunds;
  maker not paid on voided buyer charge; a piece cannot be shop-
  listed and exhibition-entered at once; left members cannot enter
  or buy on account; sourced refund adjustments cannot be voided;
  draft return refunds the fee; waitlisted entries can reprice and
  be rejected. Shifts: sub-minute and >48h refused, completion
  requires the shift ended, zero-pay refused, role qualification at
  schedule/template time, deactivation cancels future shifts, staff
  rate capped, rota/leave lists paginated, materialise validates
  staff and calendar up front, duplicate/inactive unavailability
  refused.

## 0.29.0 — 2026-02-08 â€” 2026-12-27

- Observability surfaces: `healthcheck` alias for `doctor` (container
  HEALTHCHECK), `metrics --prometheus` exposition of the stats
  numbers, and opt-in Sentry error tracking (`pip install .[sentry]`,
  offline unless `SENTRY_DSN` is set, typed errors never sent, events
  scrubbed to the log allowlist). Unexpected exceptions now log
  `command.crashed` before re-raising.

## 0.28.0 — 2026-01-26 â€” 2026-12-27

- FAQ document; deeper tests for notification generators (dry run,
  left members, SMS template requirement), CLI template/mark/requeue
  flows, scheduled export gating, class-vs-class enrolment clash and
  cancelled-commission terminality. Shop product record split into
  `shop_product_model`.

## 0.27.0 — 2026-01-13 â€” 2026-12-27

- Coverage-audit fixes: enrolment refused when no scheduled sessions
  remain (a makeup added later would have been free), underivable
  commission payment role `other` rejected, gift-card tender and
  milestone-sequence behaviour pinned by tests.
- Module splits at real seams (supplier quotes, enrolment/commission/
  glaze/material/batch/exhibition/gift/piece/billing/queue/notify
  records, membership freezes and coverage, waitlist promotion,
  booking cancellation, load lifecycle, shop payouts and sale lines,
  purchase-order totals, supplier CLI commands, notification
  preferences) with public names re-exported from the original
  modules. No behaviour change.

## 0.26.0 — 2025-11-28 â€” 2026-12-27

- Notifications outbox: templated messages (in-code defaults, strict
  variable allowlists, database overrides), member opt-out
  preferences, idempotent generators (booking reminder, piece ready,
  waitlist offer, membership expiring, aged-balance notice), manual
  enqueue with a required request id, `0600` CSV/JSON export for the
  studio's own mail tool, provider-result import with replay-safe
  delivery records, a notifications report and doctor checks.
  Nothing is sent over the network.

## 0.25.0 — 2025-11-06 â€” 2026-12-27

- Firing queue: pieces wait for a kiln load without leaving their
  input state, ordered by priority with 14-day aging; rush fees
  snapshot per entry and charge at unload through the load item
  (allowance never covers rush). Greedy fit-skip load suggestions
  with skipped reasons and gross fee estimates, ETA estimates from
  the next-free kiln slot, a firing-queue report, and doctor
  integrity/staleness checks. Adding a queued piece assigns its
  entry; remove/cancel requeues it with its place preserved.

## 0.24.0 — 2025-10-07 â€” 2026-12-27

- Exhibition/staff hardening: makers are never paid for returned
  sales (and a voided buyer charge is not refunded twice), freed
  exhibition places promote the waitlist head on sale and return,
  cancelling withdraws waitlisted entries and closing expires
  unplaced ones, award ranks stay taken after a sale, future shifts
  cannot be completed or marked no-show, shift swaps require the
  receiver to hold the shift role, rota reactivation rechecks
  overlap, kiln-duty coverage is measured in minutes (partial cover
  is a gap), timesheets page past 1,000 shifts, staff import
  updates relink the member account and match identity ignoring
  case, and gift cards gain a signed desk adjustment with a
  mandatory note. Pending migrations now apply in one transaction.

## 0.23.0 — 2025-09-10 â€” 2026-12-27

- Exhibition capacity with an entry waitlist (accepting past capacity
  waitlists without a fee; a freed place promotes the head and
  charges then), staff shift swaps that re-snapshot the receiver's
  rate, and staff unavailability windows that block scheduling,
  swaps and rota materialisation. Leave cannot be recorded over an
  existing shift.

## 0.22.0 — 2025-08-11 â€” 2026-12-27

- Weekly rota templates materialised into shifts (clashes skipped
  and reported, re-runs safe); exhibition sale returns before maker
  payout and entry asking-price updates; promo targets validated;
  gift reload/redeem request-id idempotency; sale/booking replays
  must match promo and gift terms.

## 0.21.0 — 2025-07-09 â€” 2026-12-27

- Staff and shifts: roles with hourly rates, overlap refusal,
  rate snapshotting, complete/cancel/no-show, kiln-duty coverage
  gaps in doctor and `report shift-coverage`, and timesheets that
  pay each completed shift exactly once.

## 0.20.0 — 2025-06-13 â€” 2026-12-27

- Exhibitions: a show reserves a room window against bookings,
  class sessions and other open shows; finished pieces are entered
  (one live entry per piece), accepted with an entry-fee charge,
  judged with ranked awards, and sold off the wall with the studio
  commission split and maker payout owed. Cancelling refunds fees.
  Exhibition summary report and doctor checks included.

## 0.19.2 — 2025-05-15 â€” 2026-12-27

- Gift/promo audit fixes: reversals route to the replacement-chain
  head and refuse voided cards; voiding an on-account card credits
  the purchaser; late cancellation nets the fee against the gift
  reversal; coded promos must apply or explain; min-subtotal judged
  on the original base; first-purchase means first purchase;
  membership cancel/plan-change releases promo usage; automatic
  promos load uncapped; on-account issuance is liability in revenue.
- Large modules split at record-layer seams (purchase orders, shop
  sales, class commands); doctor warns on trapped dead-card value.

## 0.19.1 — 2025-04-23 â€” 2026-12-27

- Test coverage restored toward the 93% floor: waitlist promotion
  and cancellation guards, backup verification failure checks, gift
  card lookup/issuance validation, promo pricing and usage limits,
  doctor warnings, batch ledger CLI and commission milestone guards.

## 0.19.0 — 2025-03-14 â€” 2026-12-27

- Gift cards: bearer codes stored only as hashes with a check
  character, signed balance ledger (issue/reload/redeem/reversal/
  expire/void/adjust), freeze, replace-lost, expiry sweep and
  liability reporting. Issuance is a liability, never revenue;
  redemption settles member charges and is reported apart from
  collected cash. Tender-aware shop sales, voids and returns split
  refunds across gift, paid-now and on-account tenders cent-exactly.
- Promotions: coded and automatic rules (percent or fixed, caps,
  minimum subtotal, scope and targets, stack groups, exclusivity,
  usage limits, maker/studio bearer) priced before tax, applied to
  shop, bookings and memberships with snapshot applications that
  release on void/cancel/full return.
- Booking request-id idempotency, shop sale request-id idempotency,
  series replay/move fixes, class proration and waitlist sweeps,
  import audit summaries and export row cap.
- Doctor checks for gift/promo consistency; gift liability and promo
  performance reports; operator guide and library API docs; schema
  migrations split across three modules with identical content.

## 0.18.0 — 2025-01-14 â€” 2026-12-27

- Commissions: custom orders quoted â†’ accepted â†’ in progress â†’
  ready â†’ delivered, with terms frozen at acceptance, deposit and
  milestone charges, derived money view, idempotent client payments
  by request id, piece linking (only ready pieces count toward
  quantity), final charge at ready, balance-gated delivery, and
  cancellation settlement (earned, refund due, per-piece
  disposition outcomes) with once-only refund payout that offsets
  the member credit. Commission pipeline report and doctor checks
  for overdue work, unpaid refunds and stale ready orders.
- Audit fixes: refund payout no longer double-counts, milestones
  complete only after work starts, payment roles must match the
  derived role, quote minimum quantities honoured in order
  snapshots and reorder suggestions, extreme receipt-cost variance
  needs an explicit flag, orders with received stock close as
  received, and garbage dates are refused across procurement and
  commissions.

## 0.17.0 — 2024-11-17 â€” 2026-12-27

- Procurement: suppliers (deactivate, never delete) with append-only
  price quotes in cents per kilogram; purchase orders
  draft â†’ placed â†’ partially_received â†’ received/cancelled with
  quote-snapshot expected costs, line/order cancellation and
  close-short; atomic multi-line goods receiving into the stock
  ledger at actual cost with over-receipt guards and request-id
  replay; price history (quote/expected/actual, change in bps);
  procurement, open-orders and reorder reports; doctor checks for
  overdue orders, stale drafts and receipt stock links.

## 0.16.2 — 2024-10-10 â€” 2026-12-27

- Audit fixes: withdrawal refunds net of session-cancel refunds (no
  double refund, no under-refund after a cancelled session);
  waitlist promotion skips a clashing head instead of blocking
  withdrawal; a returned consignment piece whose maker payout was
  already paid is no longer auto-relisted; series interval
  validation, zero-booking partial series refused, same-duration
  moves; offered kiln holds block load planning and cancelling a
  load promotes the waitlist; lossless CSV formula-escape
  round-trip, backup paths with `?`/`#`, revenue voided bucketed by
  void date with owing/credit split; session-refund idempotency at
  the cap, future sessions cannot be completed, and maintenance
  baseline updates apply.

## 0.16.1 — 2024-10-01 â€” 2026-12-27

- Module splits at real seams: allocation checks, attendance/clay
  issues, load piece add/remove, and stock corrections each moved
  to their own module with the old code deleted in the same commit.

## 0.16.0 — 2024-09-27 â€” 2026-12-27

- Kiln maintenance: per-kiln element service profiles with derived
  wear from unloaded loads after a baseline watermark (raw count
  authoritative, temperature-weighted and hot-minutes
  informational), unknown/ok/due-soon/overdue status, service
  records whose element changes reset wear, overdue kilns refusing
  load planning/starting without a reasoned per-load override, and
  a doctor check. Migration 27.

## 0.15.0 — 2024-09-11 â€” 2026-12-27

- Shop: products with countable stock ledgers and material-linked
  products drawing on the milligram ledger, consignment listings
  (one active per ready piece, price/commission snapshots), atomic
  sales with sequential receipt numbers, discount-before-tax
  snapshots, paid-now or on-account settlement, maker payouts
  computed on the discounted share, same-day voids, cent-exact
  partial returns, and a `sold` piece state reachable only through
  the shop. Migrations 23â€“26.

## 0.14.0 — 2024-08-28 â€” 2026-12-27

- Classes: instructors, course templates, and scheduled cohorts with
  snapshot terms and materialised sessions holding explicit
  room/wheel/table allocations that count against booking capacity in
  both directions (shared `resource_commitments` peak logic).
  Enrolment with capacity, sourced fee charges, FIFO waitlist
  promotion charged at promotion, withdrawal refunds prorated
  cent-exact by sessions remaining, session complete/cancel/makeup/
  move, offering cancellation refunds, attendance and roster,
  included-clay issues consuming material stock, and per-session
  instructor pay with statements. Migrations 18â€“22 (charge kinds
  widened for class/shop, class tables, live-enrolment uniqueness);
  migrations now run with foreign keys off and a
  `foreign_key_check` before commit so table rebuilds are safe.

## 0.13.1 — 2024-07-19 â€” 2026-12-27

- Export and backup refuse a destination equal to the live database
  path instead of replacing it and failing afterwards. Restore over
  a corrupt or empty target preserves the unreadable file untouched
  beside the restored database instead of aborting. Piece import
  gains `--on-duplicate error|skip|allow` on exact field match, so
  re-importing a pieces file no longer silently duplicates stock.

## 0.13.0 — 2024-07-14 â€” 2026-12-27

- Read-only reports (`report utilisation|revenue|pieces|kilns|
  members`): half-open periods with date bounds, one-decimal
  percentages with `null` for no data, clipped booked unit-minutes
  with no-show/buffer/maintenance separation, charged beside
  collected revenue with voided and point-in-time outstanding,
  piece aging from the latest event with stale-ready and
  long-working lists, kiln fill/outcome/fee efficiency from
  scheduled windows (no invented energy numbers), and member
  activity with an inactive follow-up list. Migration 17 adds the
  indexes the report queries use.

## 0.12.0 — 2024-07-02 â€” 2026-12-27

- Backup/restore: consistent snapshots via the SQLite online backup
  API with a SHA-256 manifest (schema version, per-table counts),
  verified before the manifest is written; read-only `backup verify`
  naming the failed check; restore that verifies first, refuses
  newer schemas, takes a verified pre-restore safety backup before
  overwriting a live database, swaps atomically, migrates older
  schemas and appends a `backup.restored` audit row. The runbook's
  manual copy instructions are replaced by the real commands.
  Nothing is ever deleted by backup code; retention stays manual.

## 0.11.0 — 2024-06-20 â€” 2026-12-27

- Import/export for members and pieces in CSV and versioned JSON:
  strict envelopes and headers, strict types, per-row savepoints with
  loud row reports, atomic and dry-run modes, duplicate policies
  (error/skip/update, never touching email or `joined_on`), piece
  state import with one honest history event, shelf resolution by
  `shelf:Name`, stable-order exports written `0600` via atomic
  rename, spreadsheet formula escaping that round-trips, and audit
  rows for both directions. Bookings and billing are not importable.
- Fixes: moving a series occurrence no longer offers its own slot to
  the waitlist first (promotion runs after the replacement exists);
  an expired waitlist offer no longer blocks direct bookings (lazy
  expiry sweep); ambiguous fall-back local times are refused instead
  of silently shifting a series anchor by an hour.

## 0.10.0 — 2024-05-19 â€” 2026-12-27

- Recurring weekly booking series in a named IANA timezone: wall-clock
  time is preserved across daylight-saving transitions, nonexistent
  local times and offset/timezone mismatches are refused, and every
  occurrence is a real booking created through the normal rules.
  Creation is all-or-nothing by default (the failing date is named);
  `--allow-partial` creates what fits, reports skipped dates, records
  skip exceptions and exits 1. `--request-id` makes creation safely
  retryable. Per-occurrence skip (normal fee policy, optionally
  waived) and fee-free atomic move are recorded as exceptions;
  cancelling an occurrence directly records a skip; cancelling a
  series touches only future occurrences. A tracked-tree secret-pattern
  guard now runs in CI.

## 0.9.0 — 2024-05-06 â€” 2026-12-27

- Waitlist for full resources, offer-and-claim: joining is refused
  when capacity is available (book directly) and allowed when blocked
  by capacity or maintenance; promotion is FIFO with fit-skipping
  recorded in the audit log; an offer holds its quantity against
  capacity for a 4-hour claim window capped at the window start;
  claiming re-validates every booking rule and charges exactly once;
  decline, cancel and expiry re-offer immediately; booking
  cancellation and early release trigger promotion in the same
  transaction. Shared booking rules were extracted into
  `booking_rules` so bookings and waitlist obey one rule set.

## 0.8.0 — 2024-04-20 â€” 2026-12-27

- Observability: environment configuration with flag-over-env
  precedence (`KILNKEEPER_DB`, `KILNKEEPER_LOG_LEVEL`,
  `KILNKEEPER_LOG_FORMAT`, `KILNKEEPER_LOG_FILE`, documented in
  `.env.example` and pinned by a test), structured logging to stderr
  in text or JSON with a strict field allowlist (no personal data),
  mutation log events emitted only after the outermost commit, a
  read-only `doctor` command reporting database health, and a `stats`
  command with studio metrics. Error tracking is a documented
  decision to skip: a local-only tool gains nothing honest from a
  network SDK.
- Packaging: multi-stage Dockerfile (non-root runtime, `doctor`
  healthcheck, `/data` volume) built and smoke-tested in CI, a
  compose service for the desk CLI, and a devcontainer with the
  locked toolchain.

## 0.7.1 — 2024-04-03 â€” 2026-12-27

- Glaze audit fixes: application cost is cumulative and capped at the
  batch cost, so water top-ups cannot create chargeable glaze and
  small applications are no longer free; voiding the sole application
  returns the piece to `bisque_fired`; mix/apply accept idempotency
  keys; superseded recipe versions and retired materials need
  explicit audited flags; toxic materials trigger the food-safe
  blocker; tiny batches that would drop ingredients and past expiry
  dates are refused; piece cost separates cost from charged. Set-based
  queries replace the low-stock, recipe-list and batch-list N+1s.

## 0.7.0 — 2024-03-10 â€” 2026-12-27

- Membership audit fixes: stock returns capped at prior consumption,
  found stock enters at zero value, balance queries error on unknown
  ids, allowance events validate kind/sign and cannot overdraw,
  adjustments are bounded and refused on cancelled periods, releases
  redirect from dead periods to the current one, and `grace_days` is
  implemented (snapshotted at sale, coverage continues through grace,
  status reports the grace state). List commands are paginated.

## 0.6.3 — 2024-01-23 â€” 2026-12-27

- Refactor: shared get-or-404 and filter clause builder adopted
  across the domain modules, batched kiln-load totals, and shared CLI
  test fixtures; duplicated query and scaffolding code deleted in the
  same commits that replaced it.

## 0.6.2 — 2023-12-30 â€” 2026-12-27

- Documentation: architecture, a command reference covering every leaf
  command (pinned to the parser by a test), an operations runbook, and
  a contributing guide. README links the set.

## 0.6.1 — 2023-12-21 â€” 2026-12-27

- Membership audit fixes: cancelling or changing a membership is
  refused while future covered bookings or kiln load items would stay
  free on top of the refund; freezes must start in the future and
  cannot cover usage already enjoyed.

## 0.6.0 — 2023-12-17 â€” 2026-12-27

- Glazes and materials: versioned recipes in exact basis points (base
  sums to 10000, additions over-and-above, food-safe blocker refusal),
  batches mixed atomically from milligram stock with largest-remainder
  allocation and weighted-average cost, a derived batch volume ledger
  (water top-ups, measurement adjustment, waste, discard, expiry), and
  applications to bisque-fired pieces with optional per-recipe markup
  charging. Piece cost read model and low-stock report with days of
  cover. `glaze` CLI commands, `material list --low-stock`, `piece cost`.

## 0.5.0 — 2023-11-27 â€” 2026-12-27

- Memberships: plan templates, sold periods with snapshotted terms, and
  an append-only allowance ledger for included wheel minutes and firing
  units. Wheel bookings and kiln load items draw on allowance first
  (judged at the booking/load start, frozen periods do not cover) and
  only the remainder is charged; early booking cancels and load
  removals/cancellations release allowance, late cancels and no-shows
  forfeit it.
- Freezes pause coverage and extend the period end, capped by the plan;
  freezing over already-covered bookings or loads is refused. Plan
  changes and cancellations refund the unelapsed term pro rata as
  sourced adjustments, with unused allowance carried over capped at the
  new plan's grant.
- `plan` and `membership` CLI commands; booking and load-item payloads
  gain gross/covered amounts alongside the net price.

## 0.4.0 — 2023-11-17 â€” 2026-12-27

- Dev toolchain pinned with uv: `uv.lock` committed, one install story
  (`pip install -e .`), `pip-audit` in the dev group.
- CI: test matrix across Python 3.10â€“3.12 and Ubuntu/macOS/Windows,
  lint/format/mypy-strict job, branch-coverage gate at the measured 92%
  floor, and a `pip-audit` dependency-audit job. Actions pinned to
  verified commit SHAs; Dependabot keeps the lockfile and actions current.
- `SECURITY.md` documents the local threat model: file permissions are
  the access control and `--actor` is attribution, not authentication.

## 0.3.1 — 2023-11-07 â€” 2026-12-27

- A piece inside a kiln load can no longer be moved by hand out from under
  the load, a piece cannot join two active loads, and unloading survives
  legacy hand-moved pieces instead of wedging.
- Kiln bookings and kiln loads cross-check each other (buffers included):
  the same kiln cannot be member-booked and fired in one window.
- Database failures (locked/corrupt file, unbindable values) surface as
  typed environment errors with exit status 2, never as tracebacks;
  kiln temperatures and resource magnitudes are validated in the domain.

## 0.3.0 — 2023-10-31 â€” 2026-12-27

- Billing ledger: charges and payments with voiding, derived member
  balances and chronological statements with running balances.
- System charges are idempotent per source: booking prices, late
  cancellation fees (replacing the voided booking charge) and firing fees
  on kiln unload can never double-charge a member.
- `billing` CLI commands for manual charges, adjustments, payments,
  balances, statements and voiding.

## 0.2.0 — 2023-10-25 â€” 2026-12-27

- Complete CLI: booking, piece, firing program and kiln load commands join
  member and resource commands, all with `--json` output and the documented
  exit-code contract.
- CLI split into per-area command modules behind a shared registry.
- README documents every top-level command; a test executes the quick-start
  commands against a fresh database so the docs cannot drift.

## 0.1.0 — 2023-10-21 â€” 2026-12-26

- Foundation: typed errors with stable codes, exact integer-cent money,
  half-open time windows, SQLite store with append-only migrations,
  transactions and an audit trail.
- Domain: members, bookable resources with maintenance windows, bookings
  with buffered capacity and cancellation fees, clay piece lifecycle,
  firing programs and kiln loads with temperature/capacity/outcome rules.
- CLI with `init`, `member` and `resource` commands.
