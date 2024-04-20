# Runbook

Operating Kilnkeeper at the studio desk: where the data lives, how to
back it up and restore it, how to upgrade, and what to do when something
looks wrong. Kilnkeeper has no server and no network access; almost
every incident is about one file.

## The database file

- One SQLite file holds everything: members, memberships, bookings,
  pieces, kiln loads, billing, glaze materials, recipes and batches,
  and the audit trail. Its path is whatever `--db` says (default
  `kilnkeeper.db` in the working directory).
- It is created with owner-only (`0600`) permissions. Anyone who can
  read it can read member emails and balances; treat it like a cash
  book. There are no passwords or payment credentials in it.
- `--actor` names in the audit trail are attribution, not
  authentication (see `SECURITY.md`).

Check which database you are about to touch before mutating anything:
`kilnkeeper --db PATH init` is safe on an existing database — it applies
pending migrations and reports the schema version without deleting
data — but the surest check is a read: `kilnkeeper --db PATH member list`.

## Backup

There is no built-in backup command yet, so back up the file honestly:

1. **Stop writers.** Make sure nobody is mid-command. Kilnkeeper
   commands are short-lived; a quiet moment at the desk is enough. Do
   not copy the file while a command is running — a copy taken
   mid-transaction can be torn.
2. **Copy with SQLite, not plain `cp`, when available.** The online
   backup is consistent even if a reader is attached:

   ```bash
   sqlite3 studio.db ".backup 'studio-2027-03-02.db'"
   ```

   If `sqlite3` is unavailable, a plain file copy while no command is
   running is acceptable:

   ```bash
   cp studio.db studio-2027-03-02.db
   ```

3. **Restrict permissions** on the copy: `chmod 600 studio-2027-03-02.db`.
4. **Verify the backup opens** before trusting it:

   ```bash
   kilnkeeper --db studio-2027-03-02.db member list
   sqlite3 studio-2027-03-02.db "PRAGMA integrity_check;"   # expect: ok
   ```

   Note that opening a backup with Kilnkeeper migrates it forward if it
   is from an older version; verify on a throwaway copy if you need the
   backup byte-identical to the original.
5. **Store copies off the desk machine** (encrypted drive or the
   studio's usual document backup). A backup on the same disk only
   protects against mistakes, not disk failure.

Suggested rhythm: daily copy, keep a week; weekly copy, keep a month.
Name files with the date so rotation is obvious. Never delete the only
copy of a database to "tidy up".

## Restore

1. Stop writers and move the current file aside — do not overwrite it
   until the restore is proven:

   ```bash
   mv studio.db studio.db.before-restore
   cp studio-2027-03-02.db studio.db
   chmod 600 studio.db
   ```

2. Verify: `kilnkeeper --db studio.db member list`, a spot-check of
   `billing balance` for a member whose balance you know, and
   `membership show --member ID` for a current member's allowance.
3. Only once the restored database is trusted, archive
   `studio.db.before-restore` with the other backups. It is the record
   of everything that happened between the backup and the incident —
   charges taken in that window will need re-entering by hand from
   receipts, using `billing charge` / `billing pay` with the original
   actor names where known.

Restoring an older backup into a newer Kilnkeeper is fine: migrations
apply on open. Restoring a newer database into an older Kilnkeeper is
not supported — upgrade the tool instead (below).

## Upgrading

1. Take a backup (above) and verify it.
2. Install the new version (`pip install --upgrade .` from a checkout,
   or the studio's usual route). The runtime has no third-party
   dependencies, so there is nothing else to update.
3. Run any command, e.g. `kilnkeeper --db studio.db init`; pending
   migrations apply automatically, each in its own transaction.
4. Check `CHANGELOG.md` for behaviour changes, and run
   `kilnkeeper --version` to confirm what is installed.

There is no downgrade path for the database. If an upgrade misbehaves,
restore the pre-upgrade backup and reinstall the previous version.

## When something looks wrong

### "database does not exist" (exit 2)

You are pointing at the wrong path, or the database was never created.
Check `--db` and the working directory. Only `init` creates a database,
deliberately: a typo must not silently start an empty studio.

### "database is locked" (exit 2)

Another Kilnkeeper command (or a SQLite shell) holds the write lock.
Commands wait up to five seconds before giving up. Find the other
process, let it finish, retry. If a process died holding the lock, the
lock clears with it; there is no lock file to delete by hand.

### "malformed / not a database" (exit 2)

The file is corrupt or is not a Kilnkeeper database at all. Stop,
preserve the file exactly as-is for diagnosis, and restore from the
latest verified backup. Do not run repair tools against the only copy.

### A member's balance looks wrong

Do not edit the database directly. Read the evidence first:

```bash
kilnkeeper --db studio.db billing statement MEMBER_ID
kilnkeeper --db studio.db billing charges MEMBER_ID --include-voided
kilnkeeper --db studio.db billing payments MEMBER_ID --include-voided
kilnkeeper --db studio.db membership allowance PERIOD_ID
```

Balances are derived from non-voided entries, so the statement always
explains the number. Booking and load payloads show gross price,
covered allowance and net price, so a covered booking that charged
less than list price explains itself. Fix mistakes with the ledger's
own tools: void the wrong entry with a reason (`billing void-charge` /
`void-payment`) and raise the correct one, or post a signed
`billing adjust`. Every fix is audited; direct SQL edits are not.

### A membership change is refused

Cancelling or changing a membership is refused while future covered
bookings or kiln load items exist — they were priced with that
period's allowance and would stay free on top of the refund. The error
details list the booking and load-item ids; cancel or move those
first, then retry. Freezes are refused for windows in the past or
containing covered usage; freeze time that has not happened yet.

### A piece is in the wrong state

`kilnkeeper --db studio.db piece history PIECE_ID` shows every move and
who made it. Move it back only along legal transitions
(`piece transition`); if the legal path does not reach the right state
(for example it was marked `picked_up` in error — a terminal state),
that is a data-repair decision for the studio manager, not something to
force. Pieces inside an active kiln load cannot be moved by hand at
all; cancel or unload the load instead.

### A kiln load is stuck

Loads move `planned → firing → cooling → unloaded` (or `planned →
cancelled`) and each step is a deliberate command — nothing advances on
a timer. Check `load show LOAD_ID` and `load items LOAD_ID`, then run
the step that matches reality (`load cool`, `load unload` with
`--outcome` for damaged pieces). A planned load that will never fire
should be `load cancel`led so its pieces return to the queue and their
firing allowance is released.

### A glaze batch looks wrong

`glaze batch-show BATCH_ID` shows the derived remaining volume and
every event behind it. Correct a measured volume with
`glaze batch-adjust --measured-ml N --note ...`; write off spills with
`glaze batch-waste`; discard a contaminated or expired bucket with
`glaze batch-discard --reason ...`. An expired batch refuses
applications until its expiry is extended with a note or it is
discarded. Stock disagreements are fixed the same way, through
`material adjust` with a note — never by editing movements.

### Commands refuse with exit 1

That is the domain saying no, with a stable error code: a booking
conflict, an illegal state transition, a duplicate email, insufficient
stock, an already-voided entry. The message (and JSON `details`) says
which rule and which record. Exit 1 is not a crash and needs no
recovery — fix the request, not the database.

## Routine checks

- Weekly: run `doctor` and act on any warn/fail (it is read-only and
  safe any time); verify the newest backup opens (above); glance at
  `piece counts` for pieces ageing in `ready` — members forget
  pickups; check `material list --low-stock` before the next glaze
  mixing day. `stats` gives the month's numbers for the studio log.
- Debugging a refusal: re-run with `--verbose --log-format json` and
  read the `command.failed` and `mutation.committed` lines on stderr;
  they carry error codes and ids, never member details.
- Monthly: review `member list --status paused` and `--status left`,
  `membership list --expiring-within-days 14`, and members with
  long-standing positive balances via `billing balance`.
- After any restore or upgrade: confirm `--version`, schema version
  via `init`, and one known balance.
