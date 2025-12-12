# Library API

Kilnkeeper is a CLI first, but every command is a thin handler over a
plain Python function. Scripts at the studio (a nightly report, a
kiosk) can import the same functions instead of shelling out. There is
no server and no network API; the library opens the same single SQLite
file the CLI uses.

## Opening a store

```python
from pathlib import Path
from kilnkeeper.store import Store

with Store.open(Path("kilnkeeper.db")) as store:
    ...
```

`Store.open` creates the file `0600` if needed and applies pending
migrations. Pass `migrate=False` for read-only work against a database
that must not be upgraded (the `doctor`/`stats` path); a schema newer
than the code is refused either way.

## Conventions every function follows

- The first argument is the store; everything else is keyword-only.
- Writes require `actor=` — a non-blank attribution string recorded in
  the audit log. It is attribution, not authentication.
- Money is integer cents everywhere (`price_cents`, `amount_cents`).
  Decimal strings exist only at the CLI boundary.
- Instants are timezone-aware `datetime` values, stored as UTC
  ISO-8601. Naive datetimes are refused, never guessed.
- Failures raise typed errors from `kilnkeeper.errors` with stable
  `code` attributes: `ValidationError`, `NotFoundError`,
  `ConflictError` and subclasses. Nothing is silently clamped,
  skipped or defaulted.
- Multi-row writes run in one transaction (`BEGIN IMMEDIATE`); nested
  calls join the outer transaction, so composing functions is safe.
- Returned dataclasses carry `to_dict()` producing JSON-ready values.

## A worked example

```python
from datetime import datetime, timezone

from kilnkeeper.billing import member_balance_cents, record_payment
from kilnkeeper.bookings import create_booking
from kilnkeeper.members import create_member
from kilnkeeper.resources import create_resource
from kilnkeeper.timewin import Window

actor = "front-desk"
member = create_member(store, name="Ada", email="ada@example.org", actor=actor)
wheel = create_resource(store, kind="wheel", name="Wheel 1", hourly_rate_cents=1200, actor=actor)
booking = create_booking(
    store,
    member_id=member.id,
    resource_id=wheel.id,
    window=Window(
        datetime(2027, 3, 1, 9, tzinfo=timezone.utc),
        datetime(2027, 3, 1, 11, tzinfo=timezone.utc),
    ),
    actor=actor,
    request_id="kiosk-2027-03-01-001",  # safe to retry
)
print(booking.price_cents, member_balance_cents(store, member.id))
record_payment(
    store,
    member_id=member.id,
    amount_cents=booking.price_cents,
    method="card",
    actor=actor,
)
```

Idempotency keys (`request_id=`) exist where a retry is plausible:
bookings, series, shop sales, commission payments, gift issuance and
goods receiving. Replaying the same key with the same payload returns
the original record; the same key with a different payload conflicts.

## Where things live

| Area | Modules |
|---|---|
| Members, resources | `members`, `resources` |
| Bookings, series, waitlist | `bookings`, `series`, `waitlist` |
| Memberships and allowance | `membership_plans`, `memberships`, `allowance` |
| Pieces, programs, loads | `pieces`, `programs`, `loads` |
| Glazes and materials | `glazes`, `glazing`, `batches`, `materials` |
| Billing and statements | `billing`, `statements` |
| Classes | `courses`, `offerings`, `class_sessions`, `enrolments`, `attendance`, `instructors`, `class_pay` |
| Shop | `shop_products`, `shop_listings`, `shop_sales`, `shop_returns` |
| Suppliers and orders | `suppliers`, `purchase_orders` |
| Commissions | `commissions`, `commission_*` |
| Gift cards | `gift_cards`, `gift_issue`, `gift_lifecycle`, `gift_redemption` |
| Exhibitions | `exhibitions`, `exhibition_entries`, `exhibition_sales` |
| Staff | `staff`, `shifts`, `shift_coverage`, `timesheets` |
| Promotions | `promos`, `pricing`, `promo_applications` |
| Firing queue | `firing_queue`, `queue_packing`, `queue_eta` |
| Notifications | `notifications`, `notify_outbox`, `notify_generate`, `notify_transfer` |
| Reports, health, metrics | `reports.*`, `doctor`, `stats` |
| Import, export, backup | `importing`, `exporting`, `backup` |

`queue_packing.suggest_load` and `queue_eta.estimate` are read-only:
they explain a packing and an ETA without creating loads or charges.
`notify_generate.generate` is idempotent by dedupe key, and
`notify_transfer` writes `0600` exports for an external mail tool —
no function in the package opens a network connection.

`pricing.evaluate_promos` is pure (no store access) and can price a
basket before anything is written; `promo_applications` records the
result with usage limits. Gift card codes are bearer secrets: the
plaintext exists only in the issuance return value, and lookup by an
unknown or mistyped code raises the same `not_found` either way.

## Stability

The CLI surface and its JSON payloads are the stable contract.
Library function signatures follow semantic versioning with the
package: additions in minor releases, removals only in majors, and
the changelog records both. Internal helpers (leading underscore) are
not API.
