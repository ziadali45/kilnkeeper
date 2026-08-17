"""Migrations 58 onwards: firing queue and notifications outbox.

Split from :mod:`kilnkeeper.schema_late` so no single module carries
the whole append-only history; order is preserved by concatenation
in ``schema.MIGRATIONS`` and never edited after shipping.
"""

from __future__ import annotations

DEPTH_MIGRATIONS: tuple[tuple[str, ...], ...] = (
    # 58: firing queue entries — pieces waiting for a load. The piece
    # itself stays in its input state (trimmed/glazing); this row is
    # the waiting record, so the stranded-piece doctor check that
    # guards *_queued states never fires on a merely queued piece.
    (
        """
        CREATE TABLE firing_queue_entries (
            id INTEGER PRIMARY KEY,
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            kind TEXT NOT NULL CHECK (kind IN ('bisque', 'glaze')),
            preferred_program_id INTEGER REFERENCES firing_programs(id),
            preferred_kiln_resource_id INTEGER REFERENCES resources(id),
            priority INTEGER NOT NULL DEFAULT 1
                CHECK (priority BETWEEN 0 AND 2),
            rush_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (rush_fee_cents >= 0),
            status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'assigned', 'fulfilled',
                    'cancelled', 'expired')),
            enqueued_at TEXT NOT NULL,
            not_before TEXT,
            expires_at TEXT,
            assigned_load_id INTEGER REFERENCES kiln_loads(id),
            assigned_at TEXT,
            fulfilled_at TEXT,
            cancelled_at TEXT,
            cancelled_by TEXT,
            cancel_reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (expires_at IS NULL OR expires_at > enqueued_at),
            CHECK (rush_fee_cents = 0 OR priority = 2),
            CHECK (status != 'assigned'
                OR (assigned_load_id IS NOT NULL AND assigned_at IS NOT NULL))
        )
        """,
        "CREATE UNIQUE INDEX firing_queue_live_piece_idx"
        " ON firing_queue_entries (piece_id)"
        " WHERE status IN ('waiting', 'assigned')",
        "CREATE INDEX firing_queue_order_idx"
        " ON firing_queue_entries (status, kind, priority, enqueued_at, id)",
        "CREATE INDEX firing_queue_load_idx ON firing_queue_entries (assigned_load_id, status)",
    ),
    # 59: rush fee snapshot on the load item it is charged through.
    # Folding rush into the item fee reuses unload charging and its
    # sourced-charge idempotency; membership allowance covers shelf
    # units only, never the rush fee.
    (
        "ALTER TABLE kiln_load_items ADD COLUMN rush_fee_cents"
        " INTEGER NOT NULL DEFAULT 0 CHECK (rush_fee_cents >= 0)",
    ),
    # 60: notification template overrides and member preferences.
    # Default templates live in code; a row here overrides per
    # (kind, channel) and reset deletes the override.
    (
        """
        CREATE TABLE notification_templates (
            kind TEXT NOT NULL CHECK (kind IN ('booking_reminder',
                'piece_ready', 'waitlist_offer', 'membership_expiring',
                'overdue_balance', 'manual')),
            channel TEXT NOT NULL CHECK (channel IN ('email', 'sms')),
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL CHECK (length(trim(body)) > 0),
            updated_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (kind, channel)
        )
        """,
        """
        CREATE TABLE member_notification_preferences (
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN ('all', 'booking_reminder',
                'piece_ready', 'waitlist_offer', 'membership_expiring',
                'overdue_balance', 'manual')),
            channel TEXT NOT NULL CHECK (channel IN ('all', 'email', 'sms')),
            opted_out INTEGER NOT NULL CHECK (opted_out IN (0, 1)),
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (member_id, kind, channel)
        )
        """,
    ),
    # 61: notification outbox — rendered, snapshotted, deduplicated.
    # Export is not sending; only an explicit mark-sent records
    # delivery, and it records the operator's assertion.
    (
        """
        CREATE TABLE notification_outbox (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN ('booking_reminder',
                'piece_ready', 'waitlist_offer', 'membership_expiring',
                'overdue_balance', 'manual')),
            channel TEXT NOT NULL CHECK (channel IN ('email', 'sms')),
            recipient TEXT NOT NULL CHECK (length(trim(recipient)) > 0),
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL CHECK (length(trim(body)) > 0),
            variables_json TEXT NOT NULL DEFAULT '{}',
            dedupe_key TEXT NOT NULL UNIQUE,
            source_type TEXT,
            source_id INTEGER,
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'exported', 'sent', 'failed',
                    'cancelled')),
            scheduled_for TEXT,
            exported_at TEXT,
            export_batch_id TEXT,
            sent_at TEXT,
            attempt_count INTEGER NOT NULL DEFAULT 0
                CHECK (attempt_count >= 0),
            last_error TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "CREATE INDEX notification_outbox_status_idx"
        " ON notification_outbox (status, scheduled_for, created_at, id)",
        "CREATE INDEX notification_outbox_member_idx"
        " ON notification_outbox (member_id, status, id)",
        "CREATE INDEX notification_outbox_source_idx"
        " ON notification_outbox (source_type, source_id)",
    ),
    # 62: delivery attempts (operator-asserted outcomes).
    (
        """
        CREATE TABLE notification_deliveries (
            id INTEGER PRIMARY KEY,
            outbox_id INTEGER NOT NULL REFERENCES notification_outbox(id),
            outcome TEXT NOT NULL CHECK (outcome IN ('sent', 'failed')),
            provider TEXT NOT NULL DEFAULT '',
            provider_ref TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE UNIQUE INDEX notification_deliveries_ref_idx"
        " ON notification_deliveries (outbox_id, provider_ref)"
        " WHERE provider_ref <> ''",
        "CREATE INDEX notification_deliveries_outbox_idx"
        " ON notification_deliveries (outbox_id, id)",
    ),
    # 63: storage units — lockers, shelves and cubbies rented to members.
    # The unit is the physical thing; who holds it, and on what terms,
    # lives on the assignment so fee changes never rewrite history.
    (
        """
        CREATE TABLE storage_units (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE CHECK (length(trim(code)) > 0),
            kind TEXT NOT NULL CHECK (kind IN ('locker', 'shelf', 'cubby')),
            location TEXT NOT NULL DEFAULT '',
            size_label TEXT NOT NULL DEFAULT '',
            monthly_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (monthly_fee_cents >= 0),
            deposit_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deposit_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'damaged', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX storage_units_status_idx ON storage_units (status, kind, code)",
    ),
    # 64: storage assignments. Fee and deposit snapshot at assignment;
    # one live assignment per unit, enforced by the partial index.
    (
        """
        CREATE TABLE storage_assignments (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES storage_units(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL CHECK (ends_on > starts_on),
            monthly_fee_cents INTEGER NOT NULL CHECK (monthly_fee_cents >= 0),
            deposit_cents INTEGER NOT NULL CHECK (deposit_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'released', 'cancelled')),
            contents_note TEXT NOT NULL DEFAULT '',
            released_on TEXT,
            release_note TEXT NOT NULL DEFAULT '',
            damage_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (damage_fee_cents >= 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((status = 'active') = (released_on IS NULL))
        )
        """,
        "CREATE UNIQUE INDEX storage_assignments_live_unit_idx"
        " ON storage_assignments (unit_id) WHERE status = 'active'",
        "CREATE INDEX storage_assignments_member_idx"
        " ON storage_assignments (member_id, status, ends_on)",
        "CREATE INDEX storage_assignments_ends_idx ON storage_assignments (status, ends_on)",
    ),
    # 65: storage renewals and overdue assessments. Each is its own row
    # so its billing charge has a stable source identity and a retried
    # command cannot charge the same extension or overdue span twice.
    (
        """
        CREATE TABLE storage_renewals (
            id INTEGER PRIMARY KEY,
            assignment_id INTEGER NOT NULL REFERENCES storage_assignments(id),
            months INTEGER NOT NULL CHECK (months BETWEEN 1 AND 24),
            previous_ends_on TEXT NOT NULL,
            new_ends_on TEXT NOT NULL CHECK (new_ends_on > previous_ends_on),
            fee_cents INTEGER NOT NULL CHECK (fee_cents >= 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX storage_renewals_assignment_idx ON storage_renewals (assignment_id, id)",
        """
        CREATE TABLE storage_overdue_assessments (
            id INTEGER PRIMARY KEY,
            assignment_id INTEGER NOT NULL REFERENCES storage_assignments(id),
            through_on TEXT NOT NULL,
            days INTEGER NOT NULL CHECK (days > 0),
            fee_cents INTEGER NOT NULL CHECK (fee_cents > 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (assignment_id, through_on)
        )
        """,
    ),
    # 66: widen charge kinds for storage rentals and tool loans.
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze', 'class', 'shop', 'commission', 'gift_card',
                'exhibition', 'storage', 'tool'
            )),
            amount_cents INTEGER NOT NULL CHECK (amount_cents != 0),
            description TEXT NOT NULL CHECK (length(trim(description)) > 0),
            source_type TEXT,
            source_id INTEGER,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "INSERT INTO charges_new (id, member_id, kind, amount_cents, description,"
        " source_type, source_id, created_by, created_at, voided_at, voided_by,"
        " void_reason) SELECT id, member_id, kind, amount_cents, description,"
        " source_type, source_id, created_by, created_at, voided_at, voided_by,"
        " void_reason FROM charges",
        "DROP TABLE charges",
        "ALTER TABLE charges_new RENAME TO charges",
        "CREATE UNIQUE INDEX charges_source_idx ON charges (source_type, source_id, kind)"
        " WHERE source_type IS NOT NULL",
        "CREATE INDEX charges_member_idx ON charges (member_id, created_at, id)",
        "CREATE INDEX charges_created_kind_idx ON charges (created_at, kind)",
    ),
    # 67: tools — the lendable catalogue. Status is stored and kept in
    # sync transactionally with loans; doctor verifies the pairing.
    (
        """
        CREATE TABLE tools (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE CHECK (length(trim(code)) > 0),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            category TEXT NOT NULL CHECK (category IN (
                'hand_tool', 'wheel_accessory', 'kiln_accessory',
                'safety', 'measuring', 'glazing', 'other')),
            replacement_value_cents INTEGER NOT NULL
                CHECK (replacement_value_cents > 0),
            deposit_cents INTEGER NOT NULL DEFAULT 0 CHECK (deposit_cents >= 0),
            daily_overdue_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (daily_overdue_fee_cents >= 0),
            condition TEXT NOT NULL DEFAULT 'good'
                CHECK (condition IN ('good', 'fair', 'damaged', 'broken')),
            status TEXT NOT NULL DEFAULT 'available'
                CHECK (status IN ('available', 'on_loan', 'out_of_service',
                    'lost', 'retired')),
            status_note TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (deposit_cents <= replacement_value_cents)
        )
        """,
        "CREATE INDEX tools_category_idx ON tools (category, status, code)",
    ),
    # 68: tool loans. Deposit, daily fee and replacement value snapshot
    # at checkout; each fee kind occurs at most once per loan, so the
    # sourced-charge identity makes retries idempotent.
    (
        """
        CREATE TABLE tool_loans (
            id INTEGER PRIMARY KEY,
            tool_id INTEGER NOT NULL REFERENCES tools(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'returned', 'lost')),
            checked_out_at TEXT NOT NULL,
            due_at TEXT NOT NULL CHECK (due_at > checked_out_at),
            returned_at TEXT,
            condition_out TEXT NOT NULL CHECK (condition_out IN
                ('good', 'fair', 'damaged', 'broken')),
            condition_in TEXT CHECK (condition_in IN
                ('good', 'fair', 'damaged', 'broken')),
            deposit_cents INTEGER NOT NULL CHECK (deposit_cents >= 0),
            daily_overdue_fee_cents INTEGER NOT NULL
                CHECK (daily_overdue_fee_cents >= 0),
            replacement_value_cents INTEGER NOT NULL
                CHECK (replacement_value_cents > 0),
            overdue_days INTEGER NOT NULL DEFAULT 0 CHECK (overdue_days >= 0),
            overdue_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (overdue_fee_cents >= 0),
            damage_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (damage_fee_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            checked_out_by TEXT NOT NULL,
            returned_by TEXT,
            lost_at TEXT,
            lost_by TEXT,
            write_off_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((status = 'returned') = (returned_at IS NOT NULL)),
            CHECK ((status = 'lost') = (lost_at IS NOT NULL))
        )
        """,
        "CREATE UNIQUE INDEX tool_loans_open_tool_idx"
        " ON tool_loans (tool_id) WHERE status = 'open'",
        "CREATE INDEX tool_loans_member_idx ON tool_loans (member_id, status, due_at)",
        "CREATE INDEX tool_loans_due_idx ON tool_loans (status, due_at)",
    ),
    # 69: payment plans schedule money already owed; they never create
    # principal. One live plan per member, enforced by partial index.
    (
        """
        CREATE TABLE payment_plans (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'defaulted', 'completed',
                    'cancelled', 'superseded')),
            total_cents INTEGER NOT NULL CHECK (total_cents > 0),
            down_payment_cents INTEGER NOT NULL DEFAULT 0
                CHECK (down_payment_cents >= 0
                    AND down_payment_cents < total_cents),
            instalment_count INTEGER NOT NULL
                CHECK (instalment_count BETWEEN 2 AND 24),
            interval TEXT NOT NULL
                CHECK (interval IN ('weekly', 'fortnightly', 'monthly')),
            first_due_on TEXT NOT NULL,
            grace_days INTEGER NOT NULL DEFAULT 3
                CHECK (grace_days BETWEEN 0 AND 30),
            late_fee_percent INTEGER NOT NULL DEFAULT 0
                CHECK (late_fee_percent BETWEEN 0 AND 25),
            late_fee_cap_cents INTEGER
                CHECK (late_fee_cap_cents IS NULL OR late_fee_cap_cents > 0),
            default_after_missed INTEGER NOT NULL DEFAULT 2
                CHECK (default_after_missed BETWEEN 1 AND 12),
            supersedes_plan_id INTEGER REFERENCES payment_plans(id),
            superseded_by_plan_id INTEGER REFERENCES payment_plans(id),
            defaulted_at TEXT,
            completed_at TEXT,
            cancelled_at TEXT,
            cancelled_by TEXT,
            cancel_reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE UNIQUE INDEX payment_plans_live_member_idx"
        " ON payment_plans (member_id) WHERE status IN ('active', 'defaulted')",
        "CREATE INDEX payment_plans_status_idx ON payment_plans (status, member_id, id)",
    ),
    # 70: instalments. Seq 0 is the down payment; paid amounts derive
    # from allocations against non-voided payments, never stored.
    (
        """
        CREATE TABLE payment_plan_instalments (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES payment_plans(id),
            seq INTEGER NOT NULL CHECK (seq >= 0),
            kind TEXT NOT NULL CHECK (kind IN ('down_payment', 'instalment')),
            due_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            late_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (late_fee_cents >= 0),
            late_fee_charge_id INTEGER REFERENCES charges(id),
            late_fee_assessed_at TEXT,
            late_fee_waived_at TEXT,
            late_fee_waived_by TEXT,
            late_fee_waive_reason TEXT NOT NULL DEFAULT '',
            settled_at TEXT,
            cancelled_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (plan_id, seq),
            CHECK ((kind = 'down_payment') = (seq = 0))
        )
        """,
        "CREATE INDEX payment_plan_instalments_due_idx"
        " ON payment_plan_instalments (due_on, plan_id, seq)",
        "CREATE INDEX payment_plan_instalments_plan_idx"
        " ON payment_plan_instalments (plan_id, due_on, seq)",
    ),
    # 71: allocations of real payments against instalments, oldest
    # first. Unique per (instalment, payment) so retries are no-ops.
    (
        """
        CREATE TABLE payment_plan_allocations (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES payment_plans(id),
            instalment_id INTEGER NOT NULL
                REFERENCES payment_plan_instalments(id),
            payment_id INTEGER NOT NULL REFERENCES payments(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (instalment_id, payment_id)
        )
        """,
        "CREATE INDEX payment_plan_allocations_payment_idx"
        " ON payment_plan_allocations (payment_id, id)",
        "CREATE INDEX payment_plan_allocations_plan_idx"
        " ON payment_plan_allocations (plan_id, instalment_id, id)",
    ),
    # 72: widen charge kinds for payment-plan late fees.
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze', 'class', 'shop', 'commission', 'gift_card',
                'exhibition', 'storage', 'tool', 'late_fee'
            )),
            amount_cents INTEGER NOT NULL CHECK (amount_cents != 0),
            description TEXT NOT NULL CHECK (length(trim(description)) > 0),
            source_type TEXT,
            source_id INTEGER,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "INSERT INTO charges_new (id, member_id, kind, amount_cents, description,"
        " source_type, source_id, created_by, created_at, voided_at, voided_by,"
        " void_reason) SELECT id, member_id, kind, amount_cents, description,"
        " source_type, source_id, created_by, created_at, voided_at, voided_by,"
        " void_reason FROM charges",
        "DROP TABLE charges",
        "ALTER TABLE charges_new RENAME TO charges",
        "CREATE UNIQUE INDEX charges_source_idx ON charges (source_type, source_id, kind)"
        " WHERE source_type IS NOT NULL",
        "CREATE INDEX charges_member_idx ON charges (member_id, created_at, id)",
        "CREATE INDEX charges_created_kind_idx ON charges (created_at, kind)",
    ),
)
