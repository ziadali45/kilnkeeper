"""Migrations 16-30: series, classes, shop, maintenance, suppliers.
Split from :mod:`kilnkeeper.schema`; order is preserved by
concatenation in ``schema.MIGRATIONS`` and never edited after shipping.
"""

from __future__ import annotations

MID_MIGRATIONS: tuple[tuple[str, ...], ...] = (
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
)
