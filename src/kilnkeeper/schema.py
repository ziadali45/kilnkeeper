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
    # 2: bookable resources and their maintenance windows.
    (
        """
        CREATE TABLE resources (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('wheel', 'kiln', 'shelf', 'table', 'room')),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            capacity INTEGER NOT NULL DEFAULT 1 CHECK (capacity >= 1),
            max_temp_c INTEGER CHECK (max_temp_c IS NULL OR max_temp_c > 0),
            hourly_rate_cents INTEGER NOT NULL DEFAULT 0 CHECK (hourly_rate_cents >= 0),
            setup_minutes INTEGER NOT NULL DEFAULT 0 CHECK (setup_minutes >= 0),
            cleanup_minutes INTEGER NOT NULL DEFAULT 0 CHECK (cleanup_minutes >= 0),
            status TEXT NOT NULL DEFAULT 'in_service'
                CHECK (status IN ('in_service', 'out_of_service', 'retired')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (kind, name)
        )
        """,
        """
        CREATE TABLE maintenance_windows (
            id INTEGER PRIMARY KEY,
            resource_id INTEGER NOT NULL REFERENCES resources(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX maintenance_resource_idx"
        " ON maintenance_windows (resource_id, starts_at, ends_at)",
    ),
    # 3: bookings.
    (
        """
        CREATE TABLE bookings (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            resource_id INTEGER NOT NULL REFERENCES resources(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1),
            status TEXT NOT NULL DEFAULT 'confirmed'
                CHECK (status IN ('confirmed', 'cancelled', 'completed', 'no_show')),
            price_cents INTEGER NOT NULL DEFAULT 0 CHECK (price_cents >= 0),
            cancellation_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cancellation_fee_cents >= 0),
            cancelled_at TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX bookings_resource_idx ON bookings (resource_id, status, starts_at, ends_at)",
        "CREATE INDEX bookings_member_idx ON bookings (member_id, status, starts_at, ends_at)",
    ),
)
