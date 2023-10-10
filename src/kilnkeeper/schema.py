"""Append-only schema migrations.

Each entry is one migration: a tuple of SQL statements applied atomically
and recorded in ``schema_migrations``. Never edit a shipped migration;
add the next one. Timestamps are UTC ISO-8601 strings, money is integer
cents, and every table that records a mutation carries its actor through
the shared ``audit_log``.
"""

from __future__ import annotations

MIGRATIONS: tuple[tuple[str, ...], ...] = (
    # 1: audit trail and members.
    (
        """
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            actor TEXT NOT NULL CHECK (length(trim(actor)) > 0),
            action TEXT NOT NULL,
            entity TEXT NOT NULL,
            entity_id INTEGER,
            detail TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX audit_log_entity_idx ON audit_log (entity, entity_id, id)",
        """
        CREATE TABLE members (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            email TEXT NOT NULL UNIQUE CHECK (email LIKE '%@%.%'),
            phone TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'left')),
            joined_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX members_status_idx ON members (status, name)",
    ),
)
