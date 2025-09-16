"""SQLite persistence: one file, owner-only, append-only migrations.

Design rules enforced here so domain modules cannot accidentally break them:

- The database file is created with ``0600`` permissions; member emails and
  balances are not world-readable.
- Migrations are append-only and contiguity-checked: version *n* may only
  run when versions ``1..n-1`` are already applied. All pending migrations
  run in one transaction, so an upgrade either lands completely or not
  at all — and a fresh database pays one commit, not one per version.
- Every multi-row write goes through :meth:`Store.transaction`, which takes
  a ``BEGIN IMMEDIATE`` write lock up front so check-then-write rules
  re-read state that cannot change underneath them. Nested calls join the
  outer transaction instead of committing early.
- Values are always bound parameters. Identifiers never come from callers.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

from kilnkeeper.errors import EnvironmentError_, ValidationError
from kilnkeeper.observability import log_event
from kilnkeeper.schema import MIGRATIONS
from kilnkeeper.timewin import format_instant, now_utc


class Store:
    """A thin, explicit wrapper around one SQLite connection."""

    def __init__(self, path: Path, *, chmod_new: bool = True) -> None:
        self.path = path
        self._depth = 0
        self._pending_events: list[dict[str, object]] = []
        self.applied_on_open: list[int] = []
        existed = path.exists()
        try:
            self._conn = sqlite3.connect(path, isolation_level=None)
        except sqlite3.Error as exc:
            raise EnvironmentError_(f"cannot open database at {path}: {exc}") from exc
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if chmod_new and not existed and str(path) != ":memory:":
            os.chmod(path, 0o600)

    @classmethod
    def open(cls, path: str | Path, *, create: bool = False, migrate: bool = True) -> Store:
        """Open an existing database, or create one when ``create`` is set.

        ``migrate=False`` is the read-only path for doctor/stats: the
        file is not created, chmod-ed, or migrated; pending migrations
        are a finding for the caller, not an action.
        """
        db_path = Path(path)
        if str(db_path) != ":memory:" and not db_path.exists() and not create:
            raise EnvironmentError_(
                f"database does not exist: {db_path} (run 'kilnkeeper init' first)"
            )
        if create and str(db_path) != ":memory:":
            parent = db_path.parent
            if str(parent) and not parent.exists():
                raise EnvironmentError_(f"database directory does not exist: {parent}")
        store = cls(db_path, chmod_new=migrate)
        if migrate:
            store.applied_on_open = store.migrate()
        return store

    def close(self) -> None:
        self._conn.close()

    def backup_to(self, destination: str | Path) -> None:
        """Consistent snapshot via the SQLite online backup API.

        Never a raw file copy: a copy of a live database can capture a
        torn state, while the backup API produces a consistent image
        even if another connection is mid-transaction.
        """
        target = sqlite3.connect(str(destination), isolation_level=None)
        try:
            self._conn.backup(target)
        finally:
            target.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- migrations -----------------------------------------------------

    def applied_migrations(self) -> list[int]:
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if row is None:
            return []
        return sorted(
            int(r["version"]) for r in self._conn.execute("SELECT version FROM schema_migrations")
        )

    @staticmethod
    def expected_schema_version() -> int:
        return len(MIGRATIONS)

    def schema_version(self) -> int:
        applied = self.applied_migrations()
        return applied[-1] if applied else 0

    def migrate(self) -> list[int]:
        """Apply pending migrations in order; returns versions applied now."""
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied = set(self.applied_migrations())
        expected = list(range(1, len(MIGRATIONS) + 1))
        if sorted(applied) != expected[: len(applied)]:
            raise EnvironmentError_(
                f"schema migrations are not contiguous: applied={sorted(applied)}"
            )
        pending = [
            (version, statements)
            for version, statements in enumerate(MIGRATIONS, start=1)
            if version not in applied
        ]
        if not pending:
            return []
        # Table rebuilds (create/copy/drop/rename) cannot run with
        # foreign keys enforced: dropping the old parent table is an
        # implicit delete the children still reference. Follow the
        # SQLite-recommended procedure — FK off outside the
        # transaction, verify with foreign_key_check before commit,
        # FK back on afterwards whatever happens. One transaction for
        # the whole pending set: a failed upgrade leaves the database
        # exactly as it was, never half-migrated.
        self._conn.execute("PRAGMA foreign_keys = OFF")
        try:
            with self.transaction():
                for version, statements in pending:
                    for statement in statements:
                        self._conn.execute(statement)
                    self._conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        (version, format_instant(now_utc())),
                    )
                violations = self._conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise EnvironmentError_(
                        f"migrations {pending[0][0]}..{pending[-1][0]} left "
                        f"{len(violations)} foreign key violations; rolled back"
                    )
        finally:
            self._conn.execute("PRAGMA foreign_keys = ON")
        return [version for version, _ in pending]

    # -- transactions ---------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One write transaction; nested calls join the outer one."""
        if self._depth > 0:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self._conn.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            self._pending_events.clear()
            raise
        else:
            self._conn.execute("COMMIT")
            self._flush_pending_events()
        finally:
            self._depth = 0

    def _flush_pending_events(self) -> None:
        events, self._pending_events = self._pending_events, []
        if not events:
            return
        for event in events:
            # The mutation already committed; a failing log sink must
            # never turn it into a reported failure.
            with suppress(Exception):
                log_event(logging.INFO, "mutation.committed", **event)

    @contextmanager
    def savepoint(self, name: str) -> Iterator[None]:
        """A named savepoint inside the current transaction (import rows)."""
        if not name.replace("_", "").isalnum():
            raise ValidationError(f"invalid savepoint name: {name!r}")
        self._conn.execute(f"SAVEPOINT {name}")
        pending_at_entry = len(self._pending_events)
        try:
            yield
        except BaseException:
            self._conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            self._conn.execute(f"RELEASE SAVEPOINT {name}")
            del self._pending_events[pending_at_entry:]
            raise
        else:
            self._conn.execute(f"RELEASE SAVEPOINT {name}")

    # -- query helpers ----------------------------------------------------

    def execute(
        self, sql: str, params: Sequence[object] | Mapping[str, object] = ()
    ) -> sqlite3.Cursor:
        bound = params if isinstance(params, Mapping) else tuple(params)
        return self._conn.execute(sql, bound)

    def one(
        self, sql: str, params: Sequence[object] | Mapping[str, object] = ()
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.execute(sql, params).fetchone()
        return row

    def all(
        self, sql: str, params: Sequence[object] | Mapping[str, object] = ()
    ) -> list[sqlite3.Row]:
        return list(self.execute(sql, params).fetchall())

    def scalar(self, sql: str, params: Sequence[object] | Mapping[str, object] = ()) -> object:
        row = self.one(sql, params)
        return None if row is None else row[0]

    # -- audit ------------------------------------------------------------

    def audit(
        self,
        *,
        actor: str,
        action: str,
        entity: str,
        entity_id: int | None,
        detail: dict[str, object] | None = None,
    ) -> None:
        """Append one audit row. Callers run this inside their transaction.

        The allowlisted shadow event is queued and logged only when the
        outermost transaction commits; ``detail`` never reaches the log.
        """
        self._conn.execute(
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                actor,
                action,
                entity,
                entity_id,
                json.dumps(detail or {}, sort_keys=True),
                format_instant(now_utc()),
            ),
        )
        self._pending_events.append(
            {"actor": actor, "action": action, "entity": entity, "entity_id": entity_id}
        )
        if self._depth == 0:
            self._flush_pending_events()
