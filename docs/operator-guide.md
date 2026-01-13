# Operator guide

A first week with Kilnkeeper, in the order a studio actually meets the
problems. Every command takes `--actor` where it writes; the actor is
recorded in the audit log, so use a name the desk recognises
(`--actor front-desk` below). Add `--json` anywhere for machine-readable
output; amounts in JSON are integer cents, amounts you type are decimal
(`12.50`).

## Day one: database, members, resources

```sh
kilnkeeper init
kilnkeeper member add --name "Ada Lovelace" --email ada@example.org --actor front-desk
kilnkeeper resource add --kind wheel --name "Wheel 1" --hourly-rate 12.00 --actor front-desk
kilnkeeper resource add --kind kiln --name "Kiln A" --max-temp-c 1300 --actor front-desk
kilnkeeper resource add --kind shelf --name "Greenware shelf" --capacity 40 --actor front-desk
```

The database is one SQLite file created with `0600` permissions. Back
it up before anything else matters:

```sh
kilnkeeper backup create --out ~/backups/kilnkeeper-$(date +%F).db --actor front-desk
kilnkeeper doctor
```

`doctor` is read-only and safe from cron: exit 0 means healthy, 1 means
warnings worth reading, 2 means the database could not be opened.

## Bookings and the waitlist

```sh
kilnkeeper booking create --member 1 --resource 1 \
  --start 2027-03-01T09:00:00Z --end 2027-03-01T11:00:00Z --actor front-desk
kilnkeeper booking list --member 1
kilnkeeper booking cancel 1 --actor front-desk
```

Setup and cleanup buffers on the resource are honoured in conflict
checks, so back-to-back bookings need the buffer gap. Cancelling
inside 24 hours charges half the net price as a late fee and offers
the freed capacity to the waitlist in the same transaction. A member
who cannot get a slot joins the waitlist and is offered a time-boxed
hold when capacity frees:

```sh
kilnkeeper waitlist join --member 1 --resource 1 \
  --start 2027-03-01T09:00:00Z --end 2027-03-01T11:00:00Z --actor front-desk
kilnkeeper waitlist list --resource 1
```

Weekly regulars get a series instead of twelve manual bookings;
exceptions skip or move single occurrences without touching the rest.

## Memberships

```sh
kilnkeeper plan add --name "Monthly Maker" --price 90.00 --period-days 30 \
  --wheel-minutes 600 --firing-units 10 --actor front-desk
kilnkeeper membership sell --member 1 --plan 1 --actor front-desk
kilnkeeper membership show --member 1
```

Covered wheel minutes are consumed from the allowance ledger at
booking time and handed back on an early cancel; a late cancel of a
fully covered booking forfeits the minutes and charges no money.
Freezing extends the period end by the frozen span. Renewal grants
fresh allowance; unused allowance does not roll over.

## Pieces, kiln loads, glazes

```sh
kilnkeeper piece create --member 1 --title "Mug" --clay-body stoneware \
  --weight-grams 400 --actor front-desk
kilnkeeper piece transition 1 drying --actor front-desk
kilnkeeper program create --name "Bisque 06" --kind bisque --target-temp-c 1000 \
  --ramp-c-per-hour 150 --actor front-desk
kilnkeeper load plan --kiln 2 --program 1 \
  --start 2027-03-02T08:00:00Z --end 2027-03-02T20:00:00Z --actor front-desk
kilnkeeper load add-piece 1 1 --actor front-desk
kilnkeeper load start 1 --actor front-desk
kilnkeeper load cool 1 --actor front-desk
kilnkeeper load unload 1 --actor front-desk
```

Piece states are a guarded lifecycle (thrown → drying → trimmed → bisque → glazing →
glaze-fired → ready → picked up, with cracked/discarded exits); illegal jumps are
refused with the allowed next states in the error. Glaze recipes,
batches and applications track material cost per piece; mixing a batch
consumes ingredient stock and prices the batch from what it actually
used.

## Money: charges, payments, statements

Everything a member owes is a charge; everything they hand over is a
payment. Balances are always derived, never stored:

```sh
kilnkeeper billing balance 1
kilnkeeper billing pay --member 1 --amount 90.00 --method card --actor front-desk
kilnkeeper billing statement 1
```

Voiding is the only correction path — charges and payments are never
edited or deleted, so a statement always explains itself.

## Gift cards and promotions

A gift card is stored value the studio owes the bearer; issuing one is
not revenue and redeeming one is not new cash. The code is shown once
at issuance and stored only as a hash:

```sh
kilnkeeper gift issue --amount 50.00 --method card --actor front-desk
kilnkeeper gift balance XXXX-XXXX-XXXX-XXXX
kilnkeeper shop sell --product 1:1 --gift-card XXXX-XXXX-XXXX-XXXX --actor front-desk
kilnkeeper report gift-cards
```

Promotions reduce price before tax; gift cards pay what remains. A
rule is either coded (the customer presents it) or automatic:

```sh
kilnkeeper promo add --name "Spring" --code SPRING10 --percent 10 \
  --scope shop --actor front-desk
kilnkeeper promo check --code SPRING10 --scope shop --subtotal 40.00
kilnkeeper report promos
```

`promo check` is read-only and consumes no usage. Applications snapshot
the rule terms, so editing a rule never rewrites past sales; voiding a
sale or returning everything releases the application and frees usage.

## Classes, shop, suppliers, commissions

Courses snapshot their terms into offerings; enrolment charges the
fee, waitlisted members are promoted into freed seats, and instructors
are paid per taught session. The shop sells studio products and
consigned member pieces, with maker payouts derived from each sale.
Suppliers, quotes and purchase orders track material spend and
receiving; reorder suggestions net off stock already on order.
Commissions run quote → accept → work → ready → deliver, with deposit,
milestones and a cancellation settlement that states exactly what was
earned and what is refundable.

## Exhibitions and staff

A show reserves the gallery: create it as a draft, take entries of
finished pieces, accept them (the entry fee is charged then, not on
entry), then open it — opening commits the room against bookings and
classes for the whole window. Judge while it is open, sell off the
wall with the studio commission split, and pay makers from
`exhibition sales --payout-status owed`. Cancelling a show withdraws
live entries and refunds accepted fees.

Staff carry a role and hourly rate; shifts snapshot the rate and
refuse overlaps for one person. `report shift-coverage` lists live
kiln loads with no technician overlapping, and `doctor` warns about
the same gaps. Complete shifts as they are worked, then
`staff pay-timesheet` pays each completed shift exactly once. Weekly
rota templates materialise into shifts a week at a time; clashes are
skipped and reported rather than aborting the run, and re-running a
week creates nothing twice. A shift can be swapped to another person
(the receiver's rate is snapshotted afresh) unless they already have
an overlapping shift or recorded leave. Record leave with
`staff leave-add` before building the rota: unavailability blocks
scheduling, swaps and rota materialisation, and leave cannot be
recorded over a shift that already exists — swap or cancel that
shift first. Cancelling leave reopens the window immediately.

Exhibitions may cap accepted entries with `--max-entries`. Accepting
past capacity waitlists the entry without charging the fee; when an
accepted entry is withdrawn or returned, the head of the waitlist is
promoted and charged at that moment. A sale can be returned before
the maker is paid: the buyer is refunded, the piece goes back to
ready, and the maker's owed payout disappears with the sale.

```sh
kilnkeeper exhibition create --name "Spring Show" --room 3 \
  --starts 2027-05-01T10:00:00Z --ends 2027-05-04T10:00:00Z \
  --entry-fee 5.00 --commission-percent 20 --actor front-desk
kilnkeeper staff add --name "Tess" --role technician \
  --hourly-rate 20.00 --actor manager
kilnkeeper report shift-coverage --days 7
```

## Firing queue and notifications

Pieces waiting for a kiln join the firing queue (`queue enqueue`)
without leaving their input state. Order is priority first (rush,
normal, low), then waiting time, with a 14-day aging bump so nothing
waits forever. `queue suggest --program N` packs the queue greedily
into one load, skipping pieces that do not fit and saying why; it
never creates or fills a load — run the printed commands yourself.
Rush fees snapshot per entry and are charged at unload; membership
allowance never covers rush.

Notifications are an outbox, not a sender. `notify generate` queues
templated messages (booking reminders, piece-ready, waitlist offers,
membership expiry, aged balances) idempotently — running it twice
queues nothing twice. `notify export` writes a `0600` CSV or JSON
file for the studio's own mail tool; treat that file as personal
data, because it carries recipients and bodies. After sending,
`notify import-results` records provider outcomes, and re-importing
the same file is safe. Members can opt out per kind or channel
(`notify prefs set`); opted-out members are skipped and counted,
never silently queued. `report notifications` and `doctor` flag
stale queued or exported messages.

## Weekly rhythm

```sh
kilnkeeper report revenue --from 2027-03-01 --to 2027-03-08
kilnkeeper report utilisation --from 2027-03-01 --to 2027-03-08
kilnkeeper report pieces --stale-days 14
kilnkeeper stats
kilnkeeper doctor
```

Revenue separates charged from collected, and gift redemptions from
both. `stats` is the metrics window; `doctor` is the health check.
Structured logs (JSON or text, allowlisted fields only) go to stderr or
a configured file — see the architecture document for the exact
fields and why there is no hosted error tracking.
