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
    # 4: clay pieces and their lifecycle history.
    (
        """
        CREATE TABLE pieces (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            clay_body TEXT NOT NULL CHECK (length(trim(clay_body)) > 0),
            weight_grams INTEGER NOT NULL CHECK (weight_grams > 0),
            shelf_units INTEGER NOT NULL DEFAULT 1 CHECK (shelf_units >= 1),
            state TEXT NOT NULL DEFAULT 'thrown' CHECK (state IN (
                'thrown', 'drying', 'trimmed', 'bisque_queued', 'bisque_fired',
                'glazing', 'glaze_queued', 'glaze_fired', 'ready', 'picked_up',
                'cracked', 'discarded'
            )),
            shelf_resource_id INTEGER REFERENCES resources(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX pieces_member_idx ON pieces (member_id, state, id)",
        "CREATE INDEX pieces_state_idx ON pieces (state, updated_at, id)",
        """
        CREATE TABLE piece_events (
            id INTEGER PRIMARY KEY,
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            from_state TEXT,
            to_state TEXT NOT NULL,
            actor TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX piece_events_piece_idx ON piece_events (piece_id, id)",
    ),
    # 5: firing programs.
    (
        """
        CREATE TABLE firing_programs (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
            kind TEXT NOT NULL CHECK (kind IN ('bisque', 'glaze')),
            target_temp_c INTEGER NOT NULL CHECK (target_temp_c BETWEEN 100 AND 1400),
            ramp_c_per_hour INTEGER NOT NULL CHECK (ramp_c_per_hour > 0),
            hold_minutes INTEGER NOT NULL DEFAULT 0 CHECK (hold_minutes >= 0),
            cool_minutes INTEGER NOT NULL DEFAULT 0 CHECK (cool_minutes >= 0),
            fee_per_unit_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_per_unit_cents >= 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    # 6: kiln loads and their pieces.
    (
        """
        CREATE TABLE kiln_loads (
            id INTEGER PRIMARY KEY,
            kiln_resource_id INTEGER NOT NULL REFERENCES resources(id),
            program_id INTEGER NOT NULL REFERENCES firing_programs(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            state TEXT NOT NULL DEFAULT 'planned' CHECK (state IN (
                'planned', 'firing', 'cooling', 'unloaded', 'cancelled'
            )),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX kiln_loads_kiln_idx ON kiln_loads (kiln_resource_id, state, starts_at)",
        """
        CREATE TABLE kiln_load_items (
            id INTEGER PRIMARY KEY,
            load_id INTEGER NOT NULL REFERENCES kiln_loads(id),
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            shelf_units INTEGER NOT NULL CHECK (shelf_units >= 1),
            fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
            outcome TEXT CHECK (outcome IN ('ok', 'cracked', 'melted', 'underfired')),
            UNIQUE (load_id, piece_id)
        )
        """,
        "CREATE INDEX kiln_load_items_piece_idx ON kiln_load_items (piece_id)",
    ),
    # 7: billing — charges and payments.
    (
        """
        CREATE TABLE charges (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment'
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
        "CREATE UNIQUE INDEX charges_source_idx ON charges (source_type, source_id, kind)"
        " WHERE source_type IS NOT NULL",
        "CREATE INDEX charges_member_idx ON charges (member_id, created_at, id)",
        """
        CREATE TABLE payments (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL CHECK (method IN ('cash', 'card', 'transfer', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            received_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT
        )
        """,
        "CREATE INDEX payments_member_idx ON payments (member_id, created_at, id)",
    ),
    # 8: memberships. The charges table is rebuilt once to widen its kind
    # CHECK for both 'membership' and the later 'glaze' kind, so the glazes
    # round does not rebuild it a second time. No table references charges,
    # so the rebuild is a plain create/copy/drop/rename inside the
    # migration transaction, with both indexes recreated.
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze'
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
        """
        CREATE TABLE membership_plans (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            period_days INTEGER NOT NULL CHECK (period_days BETWEEN 1 AND 366),
            included_wheel_minutes INTEGER NOT NULL DEFAULT 0
                CHECK (included_wheel_minutes >= 0),
            included_firing_units INTEGER NOT NULL DEFAULT 0
                CHECK (included_firing_units >= 0),
            max_freeze_days INTEGER NOT NULL DEFAULT 0 CHECK (max_freeze_days >= 0),
            grace_days INTEGER NOT NULL DEFAULT 0 CHECK (grace_days >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE membership_periods (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            plan_id INTEGER NOT NULL REFERENCES membership_plans(id),
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            period_days INTEGER NOT NULL CHECK (period_days > 0),
            included_wheel_minutes INTEGER NOT NULL CHECK (included_wheel_minutes >= 0),
            included_firing_units INTEGER NOT NULL CHECK (included_firing_units >= 0),
            max_freeze_days INTEGER NOT NULL CHECK (max_freeze_days >= 0),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'cancelled')),
            cancelled_at TEXT,
            cancel_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX membership_periods_member_idx"
        " ON membership_periods (member_id, status, starts_at, ends_at)",
        """
        CREATE TABLE membership_freezes (
            id INTEGER PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES membership_periods(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            lifted_at TEXT
        )
        """,
        "CREATE INDEX membership_freezes_period_idx"
        " ON membership_freezes (period_id, starts_at, ends_at)",
        """
        CREATE TABLE allowance_events (
            id INTEGER PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES membership_periods(id),
            allowance TEXT NOT NULL CHECK (allowance IN ('wheel_minutes', 'firing_units')),
            kind TEXT NOT NULL CHECK (kind IN ('grant', 'consume', 'release', 'adjust')),
            amount INTEGER NOT NULL CHECK (amount != 0),
            source_type TEXT,
            source_id INTEGER,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "CREATE UNIQUE INDEX allowance_source_idx"
        " ON allowance_events (source_type, source_id, allowance, kind)"
        " WHERE source_type IS NOT NULL",
        "CREATE INDEX allowance_period_idx ON allowance_events (period_id, allowance, id)",
    ),
    # 9: membership coverage columns. price_cents / fee_cents stay the net
    # amount actually charged; gross and covered amounts explain the split.
    (
        "ALTER TABLE bookings ADD COLUMN gross_price_cents INTEGER NOT NULL DEFAULT 0",
        "UPDATE bookings SET gross_price_cents = price_cents",
        "ALTER TABLE bookings ADD COLUMN covered_minutes INTEGER NOT NULL DEFAULT 0"
        " CHECK (covered_minutes >= 0)",
        "ALTER TABLE bookings ADD COLUMN membership_period_id INTEGER"
        " REFERENCES membership_periods(id)",
        "ALTER TABLE kiln_load_items ADD COLUMN gross_fee_cents INTEGER NOT NULL DEFAULT 0",
        "UPDATE kiln_load_items SET gross_fee_cents = fee_cents",
        "ALTER TABLE kiln_load_items ADD COLUMN covered_units INTEGER NOT NULL DEFAULT 0"
        " CHECK (covered_units >= 0)",
        "ALTER TABLE kiln_load_items ADD COLUMN membership_period_id INTEGER"
        " REFERENCES membership_periods(id)",
    ),
    # 10: glaze materials, stock movements and recipes. Stock is tracked
    # in milligrams and recipe percentages in basis points so both are
    # exact integers; balances and inventory value are derived ledgers.
    (
        """
        CREATE TABLE materials (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
            reorder_threshold_mg INTEGER NOT NULL DEFAULT 0
                CHECK (reorder_threshold_mg >= 0),
            hazard TEXT NOT NULL DEFAULT ''
                CHECK (hazard IN ('', 'silica_dust', 'toxic', 'lead', 'cadmium')),
            food_safe_blocker INTEGER NOT NULL DEFAULT 0
                CHECK (food_safe_blocker IN (0, 1)),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE stock_movements (
            id INTEGER PRIMARY KEY,
            material_id INTEGER NOT NULL REFERENCES materials(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('purchase', 'consume', 'adjust', 'waste', 'return')),
            amount_mg INTEGER NOT NULL CHECK (amount_mg != 0),
            value_cents INTEGER NOT NULL DEFAULT 0,
            source_type TEXT,
            source_id INTEGER,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "CREATE INDEX stock_movements_material_idx ON stock_movements (material_id, id)",
        "CREATE UNIQUE INDEX stock_movements_source_idx"
        " ON stock_movements (source_type, source_id, material_id)"
        " WHERE source_type IS NOT NULL",
        """
        CREATE TABLE glaze_recipes (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            version INTEGER NOT NULL CHECK (version >= 1),
            supersedes_id INTEGER REFERENCES glaze_recipes(id),
            cone_min TEXT NOT NULL DEFAULT '',
            cone_max TEXT NOT NULL DEFAULT '',
            surface TEXT NOT NULL DEFAULT ''
                CHECK (surface IN ('', 'gloss', 'satin', 'matte', 'crystalline')),
            food_safe INTEGER NOT NULL DEFAULT 0 CHECK (food_safe IN (0, 1)),
            charge_markup_percent INTEGER NOT NULL DEFAULT 0
                CHECK (charge_markup_percent >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (name, version)
        )
        """,
        """
        CREATE TABLE glaze_recipe_ingredients (
            id INTEGER PRIMARY KEY,
            recipe_id INTEGER NOT NULL REFERENCES glaze_recipes(id),
            material_id INTEGER NOT NULL REFERENCES materials(id),
            role TEXT NOT NULL CHECK (role IN ('base', 'addition')),
            basis_points INTEGER NOT NULL CHECK (basis_points > 0),
            UNIQUE (recipe_id, material_id, role)
        )
        """,
        "CREATE INDEX glaze_ingredients_recipe_idx ON glaze_recipe_ingredients (recipe_id)",
    ),
    # 11: glaze batches, their volume ledger and piece applications.
    # Remaining volume is derived: initial volume plus signed events.
    (
        """
        CREATE TABLE glaze_batches (
            id INTEGER PRIMARY KEY,
            recipe_id INTEGER NOT NULL REFERENCES glaze_recipes(id),
            dry_weight_mg INTEGER NOT NULL CHECK (dry_weight_mg > 0),
            water_ml INTEGER NOT NULL DEFAULT 0 CHECK (water_ml >= 0),
            initial_volume_ml INTEGER NOT NULL CHECK (initial_volume_ml > 0),
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            specific_gravity_milli INTEGER
                CHECK (specific_gravity_milli IS NULL OR specific_gravity_milli > 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'depleted', 'discarded')),
            mixed_by TEXT NOT NULL,
            mixed_at TEXT NOT NULL,
            expires_on TEXT,
            discarded_at TEXT,
            discard_reason TEXT
        )
        """,
        "CREATE INDEX glaze_batches_recipe_idx ON glaze_batches (recipe_id, status, id)",
        """
        CREATE TABLE glaze_batch_events (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES glaze_batches(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('application', 'waste', 'adjust', 'water_added', 'discard')),
            volume_ml INTEGER NOT NULL,
            source_type TEXT,
            source_id INTEGER,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "CREATE INDEX glaze_batch_events_batch_idx ON glaze_batch_events (batch_id, id)",
        "CREATE UNIQUE INDEX glaze_batch_events_source_idx"
        " ON glaze_batch_events (source_type, source_id)"
        " WHERE source_type IS NOT NULL",
        """
        CREATE TABLE glaze_applications (
            id INTEGER PRIMARY KEY,
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            batch_id INTEGER NOT NULL REFERENCES glaze_batches(id),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            coats INTEGER NOT NULL DEFAULT 1 CHECK (coats >= 1),
            method TEXT NOT NULL DEFAULT 'dip'
                CHECK (method IN ('dip', 'pour', 'brush', 'spray')),
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            applied_by TEXT NOT NULL,
            applied_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT
        )
        """,
        "CREATE INDEX glaze_applications_piece_idx ON glaze_applications (piece_id, id)",
        "CREATE INDEX glaze_applications_batch_idx ON glaze_applications (batch_id, id)",
    ),
    # 12: snapshot plan grace_days onto sold periods. Existing periods
    # were sold under plans advertising grace, so backfill from the plan.
    (
        "ALTER TABLE membership_periods ADD COLUMN grace_days"
        " INTEGER NOT NULL DEFAULT 0 CHECK (grace_days >= 0)",
        "UPDATE membership_periods SET grace_days = COALESCE("
        " (SELECT grace_days FROM membership_plans"
        "  WHERE membership_plans.id = membership_periods.plan_id), 0)",
    ),
    # 13: toxic materials block food-safe recipes, like lead/cadmium.
    ("UPDATE materials SET food_safe_blocker = 1 WHERE hazard IN ('toxic', 'lead', 'cadmium')",),
    # 14: caller idempotency keys for mixing and applying glaze, so a
    # retried command returns the original instead of double-acting.
    (
        "ALTER TABLE glaze_batches ADD COLUMN request_id TEXT",
        "CREATE UNIQUE INDEX glaze_batches_request_idx"
        " ON glaze_batches (request_id) WHERE request_id IS NOT NULL",
        "ALTER TABLE glaze_applications ADD COLUMN request_id TEXT",
        "CREATE UNIQUE INDEX glaze_applications_request_idx"
        " ON glaze_applications (request_id) WHERE request_id IS NOT NULL",
    ),
    # 15: waitlist entries. Offer-and-claim: an offered entry holds its
    # quantity against capacity until claimed, declined or expired.
    (
        """
        CREATE TABLE waitlist_entries (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            resource_id INTEGER NOT NULL REFERENCES resources(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1),
            status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN (
                'waiting', 'offered', 'promoted', 'declined', 'expired', 'cancelled'
            )),
            expires_at TEXT NOT NULL,
            offer_expires_at TEXT,
            promoted_booking_id INTEGER REFERENCES bookings(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((status = 'offered') = (offer_expires_at IS NOT NULL)),
            CHECK ((status = 'promoted') = (promoted_booking_id IS NOT NULL))
        )
        """,
        "CREATE INDEX waitlist_resource_idx"
        " ON waitlist_entries (resource_id, status, created_at, id)",
        "CREATE INDEX waitlist_member_idx ON waitlist_entries (member_id, status, created_at, id)",
        "CREATE UNIQUE INDEX waitlist_live_unique_idx"
        " ON waitlist_entries (member_id, resource_id, starts_at, ends_at, quantity)"
        " WHERE status IN ('waiting', 'offered')",
    ),
    # 16: recurring booking series. Occurrences are materialised booking
    # rows; the series row stores the narrow weekly rule that made them.
    (
        """
        CREATE TABLE booking_series (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            resource_id INTEGER NOT NULL REFERENCES resources(id),
            quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1),
            timezone TEXT NOT NULL,
            first_starts_at TEXT NOT NULL,
            duration_minutes INTEGER NOT NULL CHECK (duration_minutes >= 15),
            interval_weeks INTEGER NOT NULL DEFAULT 1
                CHECK (interval_weeks BETWEEN 1 AND 4),
            occurrence_count INTEGER NOT NULL
                CHECK (occurrence_count BETWEEN 1 AND 52),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'cancelled', 'completed')),
            request_id TEXT UNIQUE,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE booking_series_exceptions (
            id INTEGER PRIMARY KEY,
            series_id INTEGER NOT NULL REFERENCES booking_series(id),
            occurrence_date TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('skip', 'move')),
            new_starts_at TEXT,
            new_ends_at TEXT,
            booking_id INTEGER REFERENCES bookings(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (series_id, occurrence_date),
            CHECK ((kind = 'move') = (new_starts_at IS NOT NULL)),
            CHECK (new_ends_at IS NULL OR new_ends_at > new_starts_at)
        )
        """,
        "ALTER TABLE bookings ADD COLUMN series_id INTEGER REFERENCES booking_series(id)",
        "ALTER TABLE bookings ADD COLUMN occurrence_date TEXT",
        "CREATE UNIQUE INDEX bookings_series_occurrence_idx"
        " ON bookings (series_id, occurrence_date) WHERE series_id IS NOT NULL",
        "CREATE INDEX booking_series_member_idx ON booking_series (member_id, status, id)",
    ),
    # 17: indexes the report queries actually use (revenue period scans
    # by kind/method, kiln loads starting in a period).
    (
        "CREATE INDEX charges_created_kind_idx ON charges (created_at, kind)",
        "CREATE INDEX payments_created_method_idx ON payments (created_at, method)",
        "CREATE INDEX kiln_loads_starts_state_idx ON kiln_loads (starts_at, state)",
    ),
    # 18: widen charge kinds once for both class fees and shop sales, so
    # neither round rebuilds charges again. Same create/copy/drop/rename
    # as migration 8; every charges index is recreated, including the
    # report index from migration 17.
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze', 'class', 'shop'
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
    # 19: class instructors and course templates. Terms live on the
    # course; offerings snapshot them when a cohort is scheduled.
    (
        """
        CREATE TABLE instructors (
            id INTEGER PRIMARY KEY,
            member_id INTEGER REFERENCES members(id),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            email TEXT NOT NULL UNIQUE CHECK (email LIKE '%@%.%'),
            hourly_pay_cents INTEGER NOT NULL DEFAULT 0 CHECK (hourly_pay_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE courses (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            level TEXT NOT NULL DEFAULT ''
                CHECK (level IN ('', 'intro', 'intermediate', 'advanced', 'all_levels')),
            description TEXT NOT NULL DEFAULT '',
            session_count INTEGER NOT NULL CHECK (session_count >= 1),
            session_minutes INTEGER NOT NULL CHECK (session_minutes >= 15),
            capacity INTEGER NOT NULL CHECK (capacity >= 1),
            fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
            clay_grams_included INTEGER NOT NULL DEFAULT 0
                CHECK (clay_grams_included >= 0),
            clay_material_id INTEGER REFERENCES materials(id),
            firing_units_included INTEGER NOT NULL DEFAULT 0
                CHECK (firing_units_included >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    # 20: scheduled cohorts. Offerings snapshot course terms; sessions
    # are materialised rows holding explicit resource allocations.
    (
        """
        CREATE TABLE class_offerings (
            id INTEGER PRIMARY KEY,
            course_id INTEGER NOT NULL REFERENCES courses(id),
            instructor_id INTEGER NOT NULL REFERENCES instructors(id),
            room_resource_id INTEGER NOT NULL REFERENCES resources(id),
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            session_minutes INTEGER NOT NULL CHECK (session_minutes >= 15),
            capacity INTEGER NOT NULL CHECK (capacity >= 1),
            fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
            clay_grams_included INTEGER NOT NULL DEFAULT 0
                CHECK (clay_grams_included >= 0),
            clay_material_id INTEGER REFERENCES materials(id),
            firing_units_included INTEGER NOT NULL DEFAULT 0
                CHECK (firing_units_included >= 0),
            instructor_pay_cents_per_session INTEGER NOT NULL DEFAULT 0
                CHECK (instructor_pay_cents_per_session >= 0),
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'running', 'completed', 'cancelled')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE class_sessions (
            id INTEGER PRIMARY KEY,
            offering_id INTEGER NOT NULL REFERENCES class_offerings(id),
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'completed', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            is_makeup INTEGER NOT NULL DEFAULT 0 CHECK (is_makeup IN (0, 1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (offering_id, sequence)
        )
        """,
        "CREATE INDEX class_sessions_window_idx ON class_sessions (status, starts_at, ends_at)",
        "CREATE INDEX class_sessions_offering_idx ON class_sessions (offering_id, sequence)",
        """
        CREATE TABLE class_session_resources (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES class_sessions(id),
            resource_id INTEGER NOT NULL REFERENCES resources(id),
            quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1),
            UNIQUE (session_id, resource_id)
        )
        """,
        "CREATE INDEX class_session_resources_resource_idx"
        " ON class_session_resources (resource_id, session_id)",
    ),
    # 21: enrolments, attendance, refund/clay ledgers, instructor pay.
    # Refunds and clay issues are ledger rows so sourced charges and
    # stock consumption stay idempotent per row.
    (
        """
        CREATE TABLE enrolments (
            id INTEGER PRIMARY KEY,
            offering_id INTEGER NOT NULL REFERENCES class_offerings(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            status TEXT NOT NULL DEFAULT 'enrolled'
                CHECK (status IN ('enrolled', 'waitlisted', 'withdrawn', 'completed')),
            enrolled_at TEXT NOT NULL,
            withdrawn_at TEXT,
            fee_charged_cents INTEGER NOT NULL DEFAULT 0
                CHECK (fee_charged_cents >= 0),
            created_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (offering_id, member_id)
        )
        """,
        "CREATE INDEX enrolments_offering_idx ON enrolments (offering_id, status, id)",
        "CREATE INDEX enrolments_member_idx ON enrolments (member_id, status, id)",
        """
        CREATE TABLE attendance (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES class_sessions(id),
            enrolment_id INTEGER NOT NULL REFERENCES enrolments(id),
            mark TEXT NOT NULL CHECK (mark IN ('present', 'late', 'absent', 'excused')),
            recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            UNIQUE (session_id, enrolment_id)
        )
        """,
        """
        CREATE TABLE enrolment_refunds (
            id INTEGER PRIMARY KEY,
            enrolment_id INTEGER NOT NULL REFERENCES enrolments(id),
            session_id INTEGER REFERENCES class_sessions(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE UNIQUE INDEX enrolment_refunds_session_idx"
        " ON enrolment_refunds (enrolment_id, session_id)"
        " WHERE session_id IS NOT NULL",
        """
        CREATE TABLE class_clay_issues (
            id INTEGER PRIMARY KEY,
            enrolment_id INTEGER NOT NULL REFERENCES enrolments(id),
            session_id INTEGER REFERENCES class_sessions(id),
            grams INTEGER NOT NULL CHECK (grams > 0),
            issued_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE instructor_payments (
            id INTEGER PRIMARY KEY,
            instructor_id INTEGER NOT NULL REFERENCES instructors(id),
            session_id INTEGER REFERENCES class_sessions(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'transfer'
                CHECK (method IN ('cash', 'card', 'transfer', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            paid_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT
        )
        """,
        "CREATE UNIQUE INDEX instructor_payments_session_idx"
        " ON instructor_payments (session_id)"
        " WHERE session_id IS NOT NULL AND voided_at IS NULL",
    ),
    # 22: a withdrawn enrolment is history; re-enrolling creates a new
    # row (its own sourced fee charge) instead of resurrecting the old
    # one, whose charge may already be voided. SQLite cannot drop the
    # table-level UNIQUE, so rebuild enrolments with a partial index.
    (
        """
        CREATE TABLE enrolments_new (
            id INTEGER PRIMARY KEY,
            offering_id INTEGER NOT NULL REFERENCES class_offerings(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            status TEXT NOT NULL DEFAULT 'enrolled'
                CHECK (status IN ('enrolled', 'waitlisted', 'withdrawn', 'completed')),
            enrolled_at TEXT NOT NULL,
            withdrawn_at TEXT,
            fee_charged_cents INTEGER NOT NULL DEFAULT 0
                CHECK (fee_charged_cents >= 0),
            created_by TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "INSERT INTO enrolments_new SELECT id, offering_id, member_id, status,"
        " enrolled_at, withdrawn_at, fee_charged_cents, created_by, updated_at"
        " FROM enrolments",
        "DROP TABLE enrolments",
        "ALTER TABLE enrolments_new RENAME TO enrolments",
        "CREATE UNIQUE INDEX enrolments_live_unique_idx"
        " ON enrolments (offering_id, member_id) WHERE status != 'withdrawn'",
        "CREATE INDEX enrolments_offering_idx ON enrolments (offering_id, status, id)",
        "CREATE INDEX enrolments_member_idx ON enrolments (member_id, status, id)",
    ),
    # 23: shop products and their countable stock ledger. Material-
    # linked products draw on the materials milligram ledger instead;
    # one ledger per physical stock, never two that can disagree.
    (
        """
        CREATE TABLE shop_products (
            id INTEGER PRIMARY KEY,
            sku TEXT NOT NULL UNIQUE CHECK (length(trim(sku)) > 0),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            description TEXT NOT NULL DEFAULT '',
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            material_id INTEGER REFERENCES materials(id),
            material_mg_per_unit INTEGER CHECK (material_mg_per_unit > 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((material_id IS NULL) = (material_mg_per_unit IS NULL))
        )
        """,
        """
        CREATE TABLE shop_stock_movements (
            id INTEGER PRIMARY KEY,
            product_id INTEGER NOT NULL REFERENCES shop_products(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('receive', 'sale', 'return', 'adjust', 'waste')),
            quantity INTEGER NOT NULL CHECK (quantity != 0),
            source_type TEXT,
            source_id INTEGER,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "CREATE INDEX shop_stock_product_idx ON shop_stock_movements (product_id, id)",
        "CREATE UNIQUE INDEX shop_stock_source_idx"
        " ON shop_stock_movements (source_type, source_id, product_id)"
        " WHERE source_type IS NOT NULL",
    ),
    # 24: consignment listings, sales and sale items. Sale totals and
    # item descriptions are snapshots so a reprinted receipt never
    # recomputes from changed prices.
    (
        """
        CREATE TABLE shop_listings (
            id INTEGER PRIMARY KEY,
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            commission_percent INTEGER NOT NULL DEFAULT 0
                CHECK (commission_percent BETWEEN 0 AND 100),
            status TEXT NOT NULL DEFAULT 'listed'
                CHECK (status IN ('listed', 'sold', 'withdrawn')),
            listed_by TEXT NOT NULL,
            listed_at TEXT NOT NULL,
            closed_at TEXT
        )
        """,
        "CREATE UNIQUE INDEX shop_listings_active_piece_idx"
        " ON shop_listings (piece_id) WHERE status = 'listed'",
        """
        CREATE TABLE shop_sales (
            id INTEGER PRIMARY KEY,
            receipt_number INTEGER NOT NULL UNIQUE,
            member_id INTEGER REFERENCES members(id),
            status TEXT NOT NULL DEFAULT 'completed'
                CHECK (status IN ('completed', 'voided', 'partially_returned',
                                  'returned')),
            gross_cents INTEGER NOT NULL CHECK (gross_cents >= 0),
            discount_percent INTEGER NOT NULL DEFAULT 0
                CHECK (discount_percent BETWEEN 0 AND 100),
            discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
            discount_reason TEXT NOT NULL DEFAULT '',
            tax_percent INTEGER NOT NULL DEFAULT 0
                CHECK (tax_percent BETWEEN 0 AND 100),
            tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
            total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
            payment_method TEXT CHECK (payment_method IN
                ('cash', 'card', 'transfer', 'other')),
            charge_id INTEGER REFERENCES charges(id),
            sold_by TEXT NOT NULL,
            sold_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT,
            CHECK (payment_method IS NULL OR charge_id IS NULL)
        )
        """,
        "CREATE INDEX shop_sales_sold_idx ON shop_sales (sold_at, id)",
        "CREATE INDEX shop_sales_member_idx ON shop_sales (member_id, sold_at, id)",
        """
        CREATE TABLE shop_sale_items (
            id INTEGER PRIMARY KEY,
            sale_id INTEGER NOT NULL REFERENCES shop_sales(id),
            product_id INTEGER REFERENCES shop_products(id),
            listing_id INTEGER REFERENCES shop_listings(id),
            description TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity >= 1),
            unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
            line_total_cents INTEGER NOT NULL CHECK (line_total_cents >= 0),
            returned_quantity INTEGER NOT NULL DEFAULT 0
                CHECK (returned_quantity >= 0 AND returned_quantity <= quantity),
            CHECK ((product_id IS NULL) != (listing_id IS NULL))
        )
        """,
        "CREATE INDEX shop_sale_items_sale_idx ON shop_sale_items (sale_id, id)",
    ),
    # 25: maker payouts for consigned pieces and the returns ledger.
    # Each return row sources its refund adjustment charge, mirroring
    # enrolment refunds.
    (
        """
        CREATE TABLE maker_payouts (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            listing_id INTEGER NOT NULL REFERENCES shop_listings(id),
            sale_item_id INTEGER NOT NULL REFERENCES shop_sale_items(id),
            gross_cents INTEGER NOT NULL CHECK (gross_cents >= 0),
            commission_cents INTEGER NOT NULL CHECK (commission_cents >= 0),
            owed_cents INTEGER NOT NULL CHECK (owed_cents >= 0),
            status TEXT NOT NULL DEFAULT 'owed'
                CHECK (status IN ('owed', 'paid', 'reversed')),
            paid_method TEXT CHECK (paid_method IN
                ('cash', 'card', 'transfer', 'other')),
            paid_reference TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            paid_at TEXT,
            paid_by TEXT,
            UNIQUE (sale_item_id)
        )
        """,
        "CREATE INDEX maker_payouts_member_idx ON maker_payouts (member_id, status, id)",
        """
        CREATE TABLE shop_returns (
            id INTEGER PRIMARY KEY,
            sale_id INTEGER NOT NULL REFERENCES shop_sales(id),
            sale_item_id INTEGER NOT NULL REFERENCES shop_sale_items(id),
            quantity INTEGER NOT NULL CHECK (quantity >= 1),
            refund_cents INTEGER NOT NULL CHECK (refund_cents >= 0),
            refund_method TEXT CHECK (refund_method IN
                ('cash', 'card', 'transfer', 'other')),
            reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX shop_returns_sale_idx ON shop_returns (sale_id, id)",
    ),
    # 26: pieces gain a 'sold' state, reachable only through a shop
    # sale (via_shop guard in pieces.py). Rebuild pieces widening the
    # state CHECK; child tables keep referencing the name.
    (
        """
        CREATE TABLE pieces_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            clay_body TEXT NOT NULL CHECK (length(trim(clay_body)) > 0),
            weight_grams INTEGER NOT NULL CHECK (weight_grams > 0),
            shelf_units INTEGER NOT NULL DEFAULT 1 CHECK (shelf_units >= 1),
            state TEXT NOT NULL DEFAULT 'thrown' CHECK (state IN (
                'thrown', 'drying', 'trimmed', 'bisque_queued', 'bisque_fired',
                'glazing', 'glaze_queued', 'glaze_fired', 'ready', 'picked_up',
                'cracked', 'discarded', 'sold'
            )),
            shelf_resource_id INTEGER REFERENCES resources(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "INSERT INTO pieces_new SELECT id, member_id, title, clay_body,"
        " weight_grams, shelf_units, state, shelf_resource_id, created_at,"
        " updated_at FROM pieces",
        "DROP TABLE pieces",
        "ALTER TABLE pieces_new RENAME TO pieces",
        "CREATE INDEX pieces_member_idx ON pieces (member_id, state, id)",
        "CREATE INDEX pieces_state_idx ON pieces (state, updated_at, id)",
    ),
    # 27: kiln maintenance. Element wear is derived from unloaded
    # loads after a baseline watermark (loads before the profile
    # existed, or before the last element change, never count), so
    # there is no stored counter to drift. Overrides are reasoned
    # rows, one per load that fired while overdue.
    (
        """
        CREATE TABLE kiln_maintenance_profiles (
            id INTEGER PRIMARY KEY,
            kiln_resource_id INTEGER NOT NULL UNIQUE REFERENCES resources(id),
            element_interval_firings INTEGER NOT NULL
                CHECK (element_interval_firings > 0),
            warn_percent INTEGER NOT NULL DEFAULT 80
                CHECK (warn_percent BETWEEN 1 AND 100),
            baseline_load_id INTEGER NOT NULL DEFAULT 0,
            baseline_firings INTEGER NOT NULL DEFAULT 0
                CHECK (baseline_firings >= 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE kiln_service_records (
            id INTEGER PRIMARY KEY,
            kiln_resource_id INTEGER NOT NULL REFERENCES resources(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('element_change', 'inspection', 'repair', 'cleaning')),
            performed_at TEXT NOT NULL,
            resets_elements INTEGER NOT NULL DEFAULT 0
                CHECK (resets_elements IN (0, 1)),
            baseline_load_id INTEGER,
            notes TEXT NOT NULL DEFAULT '',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX kiln_service_kiln_idx"
        " ON kiln_service_records (kiln_resource_id, performed_at, id)",
        """
        CREATE TABLE kiln_maintenance_overrides (
            id INTEGER PRIMARY KEY,
            load_id INTEGER NOT NULL REFERENCES kiln_loads(id),
            kiln_resource_id INTEGER NOT NULL REFERENCES resources(id),
            reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
            firings_since_service INTEGER NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (load_id)
        )
        """,
    ),
    # 28: material suppliers and their append-only price quotes.
    # Quotes are history, never edited: a new price is a new row.
    (
        """
        CREATE TABLE suppliers (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            contact_name TEXT NOT NULL DEFAULT '',
            email TEXT CHECK (email IS NULL OR email LIKE '%@%.%'),
            phone TEXT NOT NULL DEFAULT '',
            lead_time_days INTEGER NOT NULL DEFAULT 0 CHECK (lead_time_days >= 0),
            payment_terms_days INTEGER NOT NULL DEFAULT 0
                CHECK (payment_terms_days >= 0),
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE UNIQUE INDEX suppliers_name_idx ON suppliers (name COLLATE NOCASE)",
        "CREATE INDEX suppliers_status_idx ON suppliers (status, name)",
        """
        CREATE TABLE supplier_price_quotes (
            id INTEGER PRIMARY KEY,
            supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
            material_id INTEGER NOT NULL REFERENCES materials(id),
            unit_cost_cents_per_kg INTEGER NOT NULL
                CHECK (unit_cost_cents_per_kg >= 0),
            min_quantity_mg INTEGER NOT NULL DEFAULT 0 CHECK (min_quantity_mg >= 0),
            quoted_on TEXT NOT NULL,
            expires_on TEXT CHECK (expires_on IS NULL OR expires_on >= quoted_on),
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX supplier_quotes_lookup_idx"
        " ON supplier_price_quotes (supplier_id, material_id, quoted_on, id)",
    ),
    # 29: purchase order headers. Status is stored but always recomputed
    # from lines and receipts by the domain; stamps record transitions.
    (
        """
        CREATE TABLE purchase_orders (
            id INTEGER PRIMARY KEY,
            supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'placed', 'partially_received',
                                  'received', 'cancelled')),
            expected_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            placed_at TEXT,
            cancelled_at TEXT,
            cancel_reason TEXT,
            closed_short_at TEXT,
            close_short_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (status != 'cancelled' OR cancelled_at IS NOT NULL),
            CHECK (closed_short_at IS NULL OR close_short_reason IS NOT NULL)
        )
        """,
        "CREATE INDEX purchase_orders_status_idx ON purchase_orders (status, expected_on, id)",
        "CREATE INDEX purchase_orders_supplier_idx ON purchase_orders (supplier_id, status, id)",
    ),
    # 30: purchase order lines. Received quantity is derived from goods
    # receipts, never stored, so it cannot drift from the stock ledger.
    (
        """
        CREATE TABLE purchase_order_lines (
            id INTEGER PRIMARY KEY,
            purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
            material_id INTEGER NOT NULL REFERENCES materials(id),
            ordered_mg INTEGER NOT NULL CHECK (ordered_mg > 0),
            expected_unit_cost_cents_per_kg INTEGER
                CHECK (expected_unit_cost_cents_per_kg IS NULL
                       OR expected_unit_cost_cents_per_kg >= 0),
            note TEXT NOT NULL DEFAULT '',
            cancelled_at TEXT,
            cancel_reason TEXT,
            created_at TEXT NOT NULL,
            CHECK (cancelled_at IS NULL OR cancel_reason IS NOT NULL)
        )
        """,
        "CREATE INDEX po_lines_order_idx ON purchase_order_lines (purchase_order_id, id)",
        "CREATE INDEX po_lines_material_idx"
        " ON purchase_order_lines (material_id, purchase_order_id)",
    ),
    # 31: goods receipts. Each receipt line posts one sourced stock
    # movement at actual cost; the movement id is filled in the same
    # transaction (nullable only to break the insert cycle).
    (
        """
        CREATE TABLE goods_receipts (
            id INTEGER PRIMARY KEY,
            purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
            request_id TEXT,
            note TEXT NOT NULL DEFAULT '',
            received_by TEXT NOT NULL,
            received_at TEXT NOT NULL
        )
        """,
        "CREATE UNIQUE INDEX goods_receipts_request_idx"
        " ON goods_receipts (request_id) WHERE request_id IS NOT NULL",
        "CREATE INDEX goods_receipts_order_idx ON goods_receipts (purchase_order_id, id)",
        """
        CREATE TABLE goods_receipt_lines (
            id INTEGER PRIMARY KEY,
            receipt_id INTEGER NOT NULL REFERENCES goods_receipts(id),
            purchase_order_line_id INTEGER NOT NULL
                REFERENCES purchase_order_lines(id),
            received_mg INTEGER NOT NULL CHECK (received_mg > 0),
            actual_cost_cents INTEGER NOT NULL CHECK (actual_cost_cents >= 0),
            over_receipt INTEGER NOT NULL DEFAULT 0 CHECK (over_receipt IN (0, 1)),
            stock_movement_id INTEGER REFERENCES stock_movements(id),
            UNIQUE (receipt_id, purchase_order_line_id)
        )
        """,
        "CREATE INDEX receipt_lines_po_line_idx"
        " ON goods_receipt_lines (purchase_order_line_id, id)",
    ),
    # 32: widen charge kinds for commissions (same rebuild as 8/18).
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze', 'class', 'shop', 'commission'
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
    # 33: custom commissions. Terms snapshot at creation; money moves
    # through billing charges/payments with link tables (migration 35).
    (
        """
        CREATE TABLE commissions (
            id INTEGER PRIMARY KEY,
            client_member_id INTEGER NOT NULL REFERENCES members(id),
            maker_member_id INTEGER REFERENCES members(id),
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            description TEXT NOT NULL DEFAULT '',
            quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1),
            status TEXT NOT NULL DEFAULT 'quoted'
                CHECK (status IN ('quoted', 'accepted', 'in_progress', 'ready',
                                  'delivered', 'cancelled')),
            total_price_cents INTEGER NOT NULL CHECK (total_price_cents > 0),
            deposit_percent INTEGER NOT NULL DEFAULT 50
                CHECK (deposit_percent BETWEEN 0 AND 100),
            deposit_due_cents INTEGER NOT NULL CHECK (deposit_due_cents >= 0),
            nonrefundable_deposit_percent INTEGER NOT NULL DEFAULT 0
                CHECK (nonrefundable_deposit_percent BETWEEN 0 AND 100),
            cancellation_fee_percent INTEGER NOT NULL DEFAULT 0
                CHECK (cancellation_fee_percent BETWEEN 0 AND 100),
            cancellation_terms TEXT NOT NULL DEFAULT '',
            due_on TEXT,
            clay_body TEXT NOT NULL DEFAULT '',
            glaze_notes TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            accepted_at TEXT,
            deposit_waived_at TEXT,
            deposit_waiver_reason TEXT,
            ready_at TEXT,
            delivered_at TEXT,
            delivery_note TEXT,
            cancelled_at TEXT,
            cancel_reason TEXT,
            piece_disposition TEXT
                CHECK (piece_disposition IN ('returned_as_is', 'studio_keeps',
                                             'discard', 'client_abandons')),
            CHECK (deposit_due_cents <= total_price_cents)
        )
        """,
        "CREATE INDEX commissions_status_idx ON commissions (status, due_on, id)",
        "CREATE INDEX commissions_client_idx ON commissions (client_member_id, status, id)",
    ),
    # 34: commission milestones and piece links.
    (
        """
        CREATE TABLE commission_milestones (
            id INTEGER PRIMARY KEY,
            commission_id INTEGER NOT NULL REFERENCES commissions(id),
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            amount_cents INTEGER NOT NULL DEFAULT 0 CHECK (amount_cents >= 0),
            due_on TEXT,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'waived')),
            completed_at TEXT,
            note TEXT NOT NULL DEFAULT '',
            charge_id INTEGER UNIQUE REFERENCES charges(id),
            UNIQUE (commission_id, sequence)
        )
        """,
        "CREATE INDEX commission_milestones_idx ON commission_milestones (commission_id, sequence)",
        """
        CREATE TABLE commission_pieces (
            id INTEGER PRIMARY KEY,
            commission_id INTEGER NOT NULL REFERENCES commissions(id),
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            role TEXT NOT NULL DEFAULT 'primary'
                CHECK (role IN ('primary', 'replacement', 'extra')),
            linked_by TEXT NOT NULL,
            linked_at TEXT NOT NULL,
            unlinked_at TEXT,
            unlink_reason TEXT
        )
        """,
        "CREATE UNIQUE INDEX commission_pieces_active_idx"
        " ON commission_pieces (piece_id) WHERE unlinked_at IS NULL",
        "CREATE INDEX commission_pieces_commission_idx ON commission_pieces (commission_id, id)",
    ),
    # 35: commission payment links and cancellation refunds. Payments
    # carry no source identity in billing, so links are explicit.
    (
        """
        CREATE TABLE commission_payment_links (
            id INTEGER PRIMARY KEY,
            commission_id INTEGER NOT NULL REFERENCES commissions(id),
            payment_id INTEGER NOT NULL UNIQUE REFERENCES payments(id),
            role TEXT NOT NULL
                CHECK (role IN ('deposit', 'installment', 'final', 'other')),
            linked_by TEXT NOT NULL,
            linked_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX commission_payment_links_idx ON commission_payment_links (commission_id, id)",
        """
        CREATE TABLE commission_refunds (
            id INTEGER PRIMARY KEY,
            commission_id INTEGER NOT NULL UNIQUE REFERENCES commissions(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            adjustment_charge_id INTEGER REFERENCES charges(id),
            reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            paid_out_at TEXT,
            paid_out_method TEXT
                CHECK (paid_out_method IN ('cash', 'card', 'transfer', 'other')),
            paid_out_reference TEXT NOT NULL DEFAULT ''
        )
        """,
    ),
    # 36: commission payment request identity for idempotent retries.
    (
        "ALTER TABLE commission_payment_links ADD COLUMN request_id TEXT",
        "CREATE UNIQUE INDEX commission_payment_request_idx"
        " ON commission_payment_links (request_id) WHERE request_id IS NOT NULL",
    ),
    # 37: shop sale request identity for idempotent retries.
    (
        "ALTER TABLE shop_sales ADD COLUMN request_id TEXT",
        "CREATE UNIQUE INDEX shop_sales_request_idx"
        " ON shop_sales (request_id) WHERE request_id IS NOT NULL",
    ),
    # 38: payments gain a gift_card method and sourced identity, so a
    # gift redemption posts an idempotent payment like sourced charges.
    (
        """
        CREATE TABLE payments_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL CHECK (method IN
                ('cash', 'card', 'transfer', 'other', 'gift_card')),
            reference TEXT NOT NULL DEFAULT '',
            source_type TEXT,
            source_id INTEGER,
            received_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "INSERT INTO payments_new (id, member_id, amount_cents, method, reference,"
        " received_by, created_at, voided_at, voided_by, void_reason)"
        " SELECT id, member_id, amount_cents, method, reference, received_by,"
        " created_at, voided_at, voided_by, void_reason FROM payments",
        "DROP TABLE payments",
        "ALTER TABLE payments_new RENAME TO payments",
        "CREATE INDEX payments_member_idx ON payments (member_id, created_at, id)",
        "CREATE INDEX payments_created_method_idx ON payments (created_at, method)",
        "CREATE UNIQUE INDEX payments_source_idx"
        " ON payments (source_type, source_id, method) WHERE source_type IS NOT NULL",
    ),
    # 39: widen charge kinds for on-account gift card issuance.
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze', 'class', 'shop', 'commission', 'gift_card'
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
    # 40: booking request identity for idempotent retries.
    (
        "ALTER TABLE bookings ADD COLUMN request_id TEXT",
        "CREATE UNIQUE INDEX bookings_request_idx"
        " ON bookings (request_id) WHERE request_id IS NOT NULL",
    ),
    # 41: gift cards and their signed balance ledger. Only the code
    # hash and last four characters are stored, never the code.
    (
        """
        CREATE TABLE gift_cards (
            id INTEGER PRIMARY KEY,
            code_hash TEXT NOT NULL UNIQUE,
            code_last4 TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'frozen', 'voided', 'replaced')),
            face_cents INTEGER NOT NULL CHECK (face_cents > 0),
            purchaser_member_id INTEGER REFERENCES members(id),
            recipient_member_id INTEGER REFERENCES members(id),
            recipient_name TEXT NOT NULL DEFAULT '',
            issue_method TEXT NOT NULL CHECK (issue_method IN
                ('cash', 'card', 'transfer', 'other', 'on_account', 'comp',
                 'refund', 'replacement')),
            issue_reference TEXT NOT NULL DEFAULT '',
            issue_charge_id INTEGER REFERENCES charges(id),
            request_id TEXT UNIQUE,
            issued_by TEXT NOT NULL,
            issued_at TEXT NOT NULL,
            expires_at TEXT,
            frozen_at TEXT,
            voided_at TEXT,
            void_reason TEXT,
            replaced_by_card_id INTEGER REFERENCES gift_cards(id),
            note TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX gift_cards_status_idx ON gift_cards (status, expires_at, id)",
        """
        CREATE TABLE gift_card_events (
            id INTEGER PRIMARY KEY,
            gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('issue', 'reload', 'redeem', 'reversal', 'expire', 'void', 'adjust')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents != 0),
            source_type TEXT,
            source_id INTEGER,
            payment_id INTEGER REFERENCES payments(id),
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((source_type IS NULL) = (source_id IS NULL))
        )
        """,
        "CREATE UNIQUE INDEX gift_card_events_source_idx"
        " ON gift_card_events (source_type, source_id, gift_card_id, kind)"
        " WHERE source_type IS NOT NULL",
        "CREATE INDEX gift_card_events_card_idx ON gift_card_events (gift_card_id, id)",
    ),
    # 42: promotion rules and their targets. A promo reduces price;
    # it is never tender and carries no balance.
    (
        """
        CREATE TABLE promo_rules (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            code TEXT COLLATE NOCASE,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'retired')),
            kind TEXT NOT NULL CHECK (kind IN ('percent', 'fixed')),
            percent INTEGER CHECK (percent BETWEEN 1 AND 100),
            amount_cents INTEGER CHECK (amount_cents > 0),
            cap_cents INTEGER CHECK (cap_cents > 0),
            min_subtotal_cents INTEGER NOT NULL DEFAULT 0
                CHECK (min_subtotal_cents >= 0),
            scope TEXT NOT NULL DEFAULT 'any'
                CHECK (scope IN ('shop', 'booking', 'membership', 'commission', 'any')),
            starts_at TEXT,
            ends_at TEXT,
            usage_limit INTEGER CHECK (usage_limit > 0),
            per_member_limit INTEGER CHECK (per_member_limit > 0),
            stack_group TEXT NOT NULL DEFAULT 'default',
            exclusive INTEGER NOT NULL DEFAULT 0 CHECK (exclusive IN (0, 1)),
            combinable_with_manual INTEGER NOT NULL DEFAULT 1
                CHECK (combinable_with_manual IN (0, 1)),
            discount_bearer TEXT NOT NULL DEFAULT 'studio'
                CHECK (discount_bearer IN ('studio', 'maker')),
            includes_consignment INTEGER NOT NULL DEFAULT 0
                CHECK (includes_consignment IN (0, 1)),
            requires_membership INTEGER NOT NULL DEFAULT 0
                CHECK (requires_membership IN (0, 1)),
            first_purchase_only INTEGER NOT NULL DEFAULT 0
                CHECK (first_purchase_only IN (0, 1)),
            priority INTEGER NOT NULL DEFAULT 100,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((kind = 'percent') = (percent IS NOT NULL)),
            CHECK ((kind = 'fixed') = (amount_cents IS NOT NULL)),
            CHECK (starts_at IS NULL OR ends_at IS NULL OR starts_at < ends_at)
        )
        """,
        "CREATE UNIQUE INDEX promo_rules_code_idx ON promo_rules (code) WHERE code IS NOT NULL",
        """
        CREATE TABLE promo_rule_targets (
            id INTEGER PRIMARY KEY,
            rule_id INTEGER NOT NULL REFERENCES promo_rules(id),
            target_type TEXT NOT NULL
                CHECK (target_type IN ('product', 'plan', 'resource_kind')),
            target_id INTEGER,
            target_key TEXT,
            CHECK ((target_id IS NULL) != (target_key IS NULL)),
            UNIQUE (rule_id, target_type, target_id, target_key)
        )
        """,
        "CREATE INDEX promo_rule_targets_rule_idx ON promo_rule_targets (rule_id, id)",
    ),
    # 43: promo applications snapshot the rule at application time;
    # usage counts read applications, never rules.
    (
        """
        CREATE TABLE promo_applications (
            id INTEGER PRIMARY KEY,
            promo_rule_id INTEGER NOT NULL REFERENCES promo_rules(id),
            code TEXT,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('percent', 'fixed')),
            percent INTEGER,
            amount_cents INTEGER,
            cap_cents INTEGER,
            discount_bearer TEXT NOT NULL DEFAULT 'studio',
            source_type TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            member_id INTEGER REFERENCES members(id),
            base_cents INTEGER NOT NULL CHECK (base_cents >= 0),
            discount_cents INTEGER NOT NULL CHECK (discount_cents > 0),
            status TEXT NOT NULL DEFAULT 'applied'
                CHECK (status IN ('applied', 'released')),
            applied_at TEXT NOT NULL,
            released_at TEXT,
            release_reason TEXT,
            UNIQUE (source_type, source_id, promo_rule_id)
        )
        """,
        "CREATE INDEX promo_applications_rule_idx ON promo_applications (promo_rule_id, status)",
        "CREATE INDEX promo_applications_member_idx"
        " ON promo_applications (member_id, promo_rule_id, status)",
        "CREATE INDEX promo_applications_source_idx ON promo_applications (source_type, source_id)",
    ),
    # 44: shop sale promo/gift snapshots and explicit tender split.
    (
        "ALTER TABLE shop_sales ADD COLUMN promo_discount_cents INTEGER NOT NULL"
        " DEFAULT 0 CHECK (promo_discount_cents >= 0)",
        "ALTER TABLE shop_sales ADD COLUMN gift_tender_cents INTEGER NOT NULL"
        " DEFAULT 0 CHECK (gift_tender_cents >= 0)",
        """
        CREATE TABLE shop_sale_tenders (
            id INTEGER PRIMARY KEY,
            sale_id INTEGER NOT NULL REFERENCES shop_sales(id),
            kind TEXT NOT NULL CHECK (kind IN ('gift_card', 'paid_now', 'on_account')),
            gift_card_id INTEGER REFERENCES gift_cards(id),
            method TEXT,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            charge_id INTEGER REFERENCES charges(id),
            UNIQUE (sale_id, kind, gift_card_id)
        )
        """,
        "CREATE INDEX shop_sale_tenders_sale_idx ON shop_sale_tenders (sale_id, id)",
    ),
    # 45: booking and membership promo snapshots.
    (
        "ALTER TABLE bookings ADD COLUMN promo_discount_cents INTEGER NOT NULL"
        " DEFAULT 0 CHECK (promo_discount_cents >= 0)",
        "ALTER TABLE membership_periods ADD COLUMN list_price_cents INTEGER",
        "UPDATE membership_periods SET list_price_cents = price_cents",
        "ALTER TABLE membership_periods ADD COLUMN promo_discount_cents INTEGER"
        " NOT NULL DEFAULT 0 CHECK (promo_discount_cents >= 0)",
    ),
)
