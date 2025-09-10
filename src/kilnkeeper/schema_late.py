"""Migrations 31 onwards: procurement receipts, commissions, gift
cards and promotions. Split from :mod:`kilnkeeper.schema` so no single
module carries the whole append-only history; order is preserved by
concatenation in ``schema.MIGRATIONS`` and never edited after shipping.
"""

from __future__ import annotations

LATE_MIGRATIONS: tuple[tuple[str, ...], ...] = (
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
    # 46: exhibitions reserve a room window for a show.
    (
        """
        CREATE TABLE exhibitions (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            room_resource_id INTEGER NOT NULL REFERENCES resources(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            entry_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (entry_fee_cents >= 0),
            commission_percent INTEGER NOT NULL DEFAULT 0
                CHECK (commission_percent BETWEEN 0 AND 100),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'open', 'closed', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX exhibitions_room_idx"
        " ON exhibitions (room_resource_id, status, starts_at, ends_at)",
    ),
    # 47: exhibition entries and awards.
    (
        """
        CREATE TABLE exhibition_entries (
            id INTEGER PRIMARY KEY,
            exhibition_id INTEGER NOT NULL REFERENCES exhibitions(id),
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            asking_price_cents INTEGER NOT NULL CHECK (asking_price_cents > 0),
            status TEXT NOT NULL DEFAULT 'entered'
                CHECK (status IN ('entered', 'accepted', 'rejected',
                    'withdrawn', 'sold', 'returned')),
            fee_charge_id INTEGER REFERENCES charges(id),
            award_label TEXT NOT NULL DEFAULT '',
            award_rank INTEGER CHECK (award_rank IS NULL OR award_rank >= 1),
            judge_name TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX exhibition_entries_show_idx"
        " ON exhibition_entries (exhibition_id, status, id)",
        "CREATE UNIQUE INDEX exhibition_entries_live_piece_idx"
        " ON exhibition_entries (piece_id)"
        " WHERE status IN ('entered', 'accepted')",
    ),
    # 48: widen charge kinds for exhibition entry fees.
    (
        """
        CREATE TABLE charges_new (
            id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'booking', 'cancellation', 'firing', 'manual', 'adjustment',
                'membership', 'glaze', 'class', 'shop', 'commission', 'gift_card',
                'exhibition'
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
    # 49: exhibition sales with maker payout owed.
    (
        """
        CREATE TABLE exhibition_sales (
            id INTEGER PRIMARY KEY,
            entry_id INTEGER NOT NULL UNIQUE REFERENCES exhibition_entries(id),
            buyer_member_id INTEGER REFERENCES members(id),
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            commission_cents INTEGER NOT NULL CHECK (commission_cents >= 0),
            owed_cents INTEGER NOT NULL CHECK (owed_cents >= 0),
            payment_method TEXT NOT NULL CHECK (payment_method IN
                ('cash', 'card', 'transfer', 'other', 'on_account')),
            charge_id INTEGER REFERENCES charges(id),
            payout_status TEXT NOT NULL DEFAULT 'owed'
                CHECK (payout_status IN ('owed', 'paid')),
            paid_method TEXT CHECK (paid_method IN
                ('cash', 'card', 'transfer', 'other')),
            paid_reference TEXT NOT NULL DEFAULT '',
            sold_by TEXT NOT NULL,
            sold_at TEXT NOT NULL,
            paid_at TEXT,
            paid_by TEXT
        )
        """,
        "CREATE INDEX exhibition_sales_payout_idx ON exhibition_sales (payout_status, id)",
    ),
    # 50: staff and their shifts.
    (
        """
        CREATE TABLE staff (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            member_id INTEGER REFERENCES members(id),
            role TEXT NOT NULL CHECK (role IN
                ('desk', 'technician', 'instructor', 'manager')),
            hourly_rate_cents INTEGER NOT NULL CHECK (hourly_rate_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE staff_shifts (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            role TEXT NOT NULL CHECK (role IN
                ('desk', 'technician', 'instructor', 'manager')),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'completed', 'cancelled', 'no_show')),
            hourly_rate_cents INTEGER NOT NULL CHECK (hourly_rate_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX staff_shifts_staff_idx"
        " ON staff_shifts (staff_id, status, starts_at, ends_at)",
        "CREATE INDEX staff_shifts_window_idx ON staff_shifts (status, starts_at, ends_at)",
    ),
    # 51: timesheet payments, one row per paid shift.
    (
        """
        CREATE TABLE shift_payments (
            id INTEGER PRIMARY KEY,
            shift_id INTEGER NOT NULL UNIQUE REFERENCES staff_shifts(id),
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            method TEXT NOT NULL CHECK (method IN
                ('cash', 'card', 'transfer', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            paid_by TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX shift_payments_staff_idx ON shift_payments (staff_id, paid_at)",
    ),
    # 52: a voided shift payment must not block paying correctly.
    (
        """
        CREATE TABLE shift_payments_new (
            id INTEGER PRIMARY KEY,
            shift_id INTEGER NOT NULL REFERENCES staff_shifts(id),
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            method TEXT NOT NULL CHECK (method IN
                ('cash', 'card', 'transfer', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            paid_by TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            voided_at TEXT,
            voided_by TEXT,
            void_reason TEXT NOT NULL DEFAULT ''
        )
        """,
        "INSERT INTO shift_payments_new SELECT * FROM shift_payments",
        "DROP TABLE shift_payments",
        "ALTER TABLE shift_payments_new RENAME TO shift_payments",
        "CREATE UNIQUE INDEX shift_payments_live_idx ON shift_payments (shift_id)"
        " WHERE voided_at IS NULL",
        "CREATE INDEX shift_payments_staff_idx ON shift_payments (staff_id, paid_at)",
    ),
    # 53: gift event request identity for reload/redeem retries.
    (
        "ALTER TABLE gift_card_events ADD COLUMN request_id TEXT",
        "CREATE UNIQUE INDEX gift_card_events_request_idx"
        " ON gift_card_events (gift_card_id, request_id)"
        " WHERE request_id IS NOT NULL",
    ),
    # 54: weekly rota templates materialised into shifts.
    (
        """
        CREATE TABLE rota_templates (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
            start_minute INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1439),
            end_minute INTEGER NOT NULL CHECK (end_minute BETWEEN 1 AND 1440),
            role TEXT NOT NULL CHECK (role IN
                ('desk', 'technician', 'instructor', 'manager')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (end_minute > start_minute),
            UNIQUE (staff_id, weekday, start_minute)
        )
        """,
        "CREATE INDEX rota_templates_staff_idx ON rota_templates (staff_id, status)",
    ),
    # 55: exhibition sale returns.
    (
        "ALTER TABLE exhibition_sales ADD COLUMN returned_at TEXT",
        "ALTER TABLE exhibition_sales ADD COLUMN return_reason TEXT NOT NULL DEFAULT ''",
    ),
    # 56: exhibition capacity and entry waitlist.
    (
        "ALTER TABLE exhibitions ADD COLUMN max_entries INTEGER"
        " CHECK (max_entries IS NULL OR max_entries >= 1)",
        """
        CREATE TABLE exhibition_entries_new (
            id INTEGER PRIMARY KEY,
            exhibition_id INTEGER NOT NULL REFERENCES exhibitions(id),
            piece_id INTEGER NOT NULL REFERENCES pieces(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            asking_price_cents INTEGER NOT NULL CHECK (asking_price_cents > 0),
            status TEXT NOT NULL DEFAULT 'entered'
                CHECK (status IN ('entered', 'accepted', 'rejected',
                    'withdrawn', 'sold', 'returned', 'waitlisted')),
            fee_charge_id INTEGER REFERENCES charges(id),
            award_label TEXT NOT NULL DEFAULT '',
            award_rank INTEGER CHECK (award_rank IS NULL OR award_rank >= 1),
            judge_name TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "INSERT INTO exhibition_entries_new SELECT * FROM exhibition_entries",
        "DROP TABLE exhibition_entries",
        "ALTER TABLE exhibition_entries_new RENAME TO exhibition_entries",
        "CREATE INDEX exhibition_entries_show_idx"
        " ON exhibition_entries (exhibition_id, status, id)",
        "CREATE UNIQUE INDEX exhibition_entries_live_piece_idx"
        " ON exhibition_entries (piece_id)"
        " WHERE status IN ('entered', 'accepted', 'waitlisted')",
    ),
    # 57: staff unavailability windows.
    (
        """
        CREATE TABLE staff_unavailability (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'cancelled')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX staff_unavailability_idx"
        " ON staff_unavailability (staff_id, status, starts_at, ends_at)",
    ),
)
