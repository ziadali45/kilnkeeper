# Troubleshooting

Start with `kilnkeeper doctor` (alias `healthcheck`). It is read-only:
it reports integrity, schema, stale and stranded state, and balance
sanity, and never repairs or migrates. Exit 0 means every check
passed, 1 means a warning or failure, 2 means the database could not
be opened at all.

## The database will not open

- **Missing file.** Only `init` creates a database. Check `--db` or
  `$KILNKEEPER_DB`; a typo'd path is the usual cause.
- **Newer schema.** The file was written by a newer Kilnkeeper.
  Upgrade the program; do not downgrade the file by hand.
- **Pending migrations.** Doctor warns; the next ordinary command
  migrates inside one transaction. `doctor`, `stats`, `metrics` and
  `report` never migrate.
- **Permissions.** The database and its backups are created `0600`.
  If the file was copied with looser permissions, doctor warns;
  `chmod 600` it.

## A booking conflicts but the wheel looks free

Capacity is peak-based and buffered: setup and cleanup minutes count,
offered waitlist holds count, maintenance windows count, and an open
exhibition commits its whole room. Check `resource` maintenance,
waitlist offers, and the room's buffer settings before assuming a
bug. `doctor` names stale confirmed bookings that may be squatting.

## A member's balance looks wrong

Balances are derived, never stored: non-voided charges minus
non-voided payments. Run the member statement; every line names its
source. Sourced charges (booking, membership, enrolment, exhibition)
cannot be voided directly — cancel or withdraw the thing that raised
them, so the entitlement unwinds with the money.

## A piece is stuck

Pieces inside a non-terminal kiln load move only through the load.
Pieces with a live exhibition entry cannot be shop-listed, and vice
versa. Cracking or discarding a queued piece cancels its firing
queue entry. `doctor` flags stranded queued pieces and assigned
entries whose load is dead.

## Notifications did not send

Kilnkeeper never sends. The outbox queues, exports, and records
operator-asserted delivery outcomes. If a reminder is missing, check
preferences (opt-outs refuse enqueue), the dedupe key (replays return
the original), and whether a generate run cancelled it as stale
because the booking was cancelled first.

## Logs and error tracking

Structured logs go to stderr or `--log-file`, text or JSON, with
allowlisted fields only. `--verbose` is INFO; the default is WARNING
so scripts can parse stderr. Sentry error tracking is opt-in:
install `.[sentry]` and set `SENTRY_DSN`; without a DSN nothing
leaves the machine, typed errors are never sent, and events are
scrubbed to command, subcommand and exception type.

## Metrics

`stats` is the human report; `metrics --prometheus` renders the same
numbers as Prometheus gauges with closed-vocabulary labels. Neither
opens a socket. Scrape by running the command from your collector.
