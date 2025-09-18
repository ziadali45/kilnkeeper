"""Doctor: read-only database health checks.

Doctor reports; it never repairs, migrates, or writes audit rows.
Checks are aggregate SQL with bounded example ids and no member PII.
Exit mapping lives in the CLI: 0 all ok, 1 any warn/fail, 2 the
database cannot be opened or queried at all.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.errors import ValidationError
from kilnkeeper.kiln_maintenance import all_kiln_health
from kilnkeeper.shift_coverage import uncovered_loads
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

LARGE_DB_BYTES = 1024 * 1024 * 1024


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def _count(store: Store, sql: str, params: tuple[object, ...] = ()) -> int:
    value = store.scalar(sql, params)
    return value if isinstance(value, int) else 0


def _example_ids(store: Store, sql: str, params: tuple[object, ...] = ()) -> list[int]:
    return [int(row["id"]) for row in store.all(sql, params)]


def _integrity(store: Store) -> Check:
    rows = store.all("PRAGMA integrity_check")
    messages = [str(row[0]) for row in rows]
    if messages == ["ok"]:
        return Check("integrity", "ok", "integrity_check ok")
    return Check("integrity", "fail", "; ".join(messages[:3]))


def _foreign_keys(store: Store) -> Check:
    rows = store.all("PRAGMA foreign_key_check")
    if not rows:
        return Check("foreign_keys", "ok", "no foreign key violations")
    return Check("foreign_keys", "fail", f"{len(rows)} foreign key violation(s)")


def _schema(store: Store) -> Check:
    applied = store.applied_migrations()
    expected = store.expected_schema_version()
    version = applied[-1] if applied else 0
    if applied != list(range(1, len(applied) + 1)):
        return Check("schema_version", "fail", f"applied migrations not contiguous: {applied}")
    if version > expected:
        return Check(
            "schema_version",
            "fail",
            f"database schema v{version} is newer than this code (v{expected})",
        )
    if version < expected:
        return Check(
            "schema_version",
            "warn",
            f"schema v{version}, code expects v{expected}; run 'kilnkeeper init' to migrate",
        )
    return Check("schema_version", "ok", f"schema v{version}")


def _journal_mode(store: Store) -> Check:
    mode = str(store.scalar("PRAGMA journal_mode") or "")
    if mode == "delete":
        return Check("journal_mode", "ok", "journal_mode=delete")
    return Check("journal_mode", "warn", f"journal_mode={mode}, expected delete")


def _file_checks(store: Store) -> list[Check]:
    if str(store.path) == ":memory:" or not store.path.exists():
        return [Check("file_permissions", "ok", "in-memory database")]
    info = store.path.stat()
    checks: list[Check] = []
    if os.name == "posix":
        mode = stat.S_IMODE(info.st_mode)
        if mode == 0o600:
            checks.append(Check("file_permissions", "ok", "mode 0600"))
        else:
            checks.append(Check("file_permissions", "warn", f"mode {mode:04o}, expected 0600"))
    else:  # pragma: no cover - POSIX test environment
        checks.append(Check("file_permissions", "ok", "skipped on this platform"))
    if info.st_size > LARGE_DB_BYTES:
        checks.append(Check("file_size", "warn", f"database is {info.st_size} bytes (>1 GiB)"))
    else:
        checks.append(Check("file_size", "ok", f"{info.st_size} bytes"))
    return checks


def _table_counts(store: Store) -> Check:
    tables = [
        str(row["name"])
        for row in store.all(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    parts = []
    for table in tables:
        # Table names come from sqlite_master, never from callers.
        parts.append(f"{table}={_count(store, f'SELECT COUNT(*) FROM {table}')}")
    return Check("table_counts", "ok", " ".join(parts))


def _stale(store: Store, moment: str) -> list[Check]:
    loads = _example_ids(
        store,
        "SELECT id FROM kiln_loads WHERE state IN ('planned', 'firing', 'cooling')"
        " AND ends_at < ? ORDER BY id LIMIT 10",
        (moment,),
    )
    load_count = _count(
        store,
        "SELECT COUNT(*) FROM kiln_loads"
        " WHERE state IN ('planned', 'firing', 'cooling') AND ends_at < ?",
        (moment,),
    )
    bookings = _example_ids(
        store,
        "SELECT id FROM bookings WHERE status = 'confirmed' AND ends_at < ? ORDER BY id LIMIT 10",
        (moment,),
    )
    booking_count = _count(
        store,
        "SELECT COUNT(*) FROM bookings WHERE status = 'confirmed' AND ends_at < ?",
        (moment,),
    )
    return [
        Check(
            "stale_loads",
            "warn" if load_count else "ok",
            f"{load_count} load(s) past their end {loads}" if load_count else "none",
        ),
        Check(
            "stale_bookings",
            "warn" if booking_count else "ok",
            f"{booking_count} confirmed booking(s) past their end {bookings}"
            if booking_count
            else "none",
        ),
    ]


def _stranded(store: Store, stale_before: str) -> Check:
    stranded = _example_ids(
        store,
        "SELECT pieces.id FROM pieces"
        " WHERE pieces.state IN ('bisque_queued', 'glaze_queued')"
        " AND NOT EXISTS (SELECT 1 FROM kiln_load_items items"
        "   JOIN kiln_loads loads ON loads.id = items.load_id"
        "   WHERE items.piece_id = pieces.id"
        "   AND loads.state IN ('planned', 'firing', 'cooling'))"
        " ORDER BY pieces.id LIMIT 10",
    )
    stranded_count = _count(
        store,
        "SELECT COUNT(*) FROM pieces"
        " WHERE pieces.state IN ('bisque_queued', 'glaze_queued')"
        " AND NOT EXISTS (SELECT 1 FROM kiln_load_items items"
        "   JOIN kiln_loads loads ON loads.id = items.load_id"
        "   WHERE items.piece_id = pieces.id"
        "   AND loads.state IN ('planned', 'firing', 'cooling'))",
    )
    if stranded_count:
        return Check(
            "stranded_pieces",
            "fail",
            f"{stranded_count} queued piece(s) in no active load {stranded}",
        )
    ready = _count(
        store,
        "SELECT COUNT(*) FROM pieces WHERE state = 'ready' AND updated_at < ?",
        (stale_before,),
    )
    if ready:
        return Check(
            "stranded_pieces", "warn", f"{ready} ready piece(s) unclaimed past stale window"
        )
    return Check("stranded_pieces", "ok", "none")


def _balances(store: Store) -> Check:
    duplicates = _count(
        store,
        "SELECT COUNT(*) FROM (SELECT 1 FROM charges"
        " WHERE source_type IS NOT NULL"
        " GROUP BY source_type, source_id, kind HAVING COUNT(*) > 1)",
    )
    voided_missing = _count(
        store,
        "SELECT COUNT(*) FROM charges WHERE voided_at IS NOT NULL"
        " AND (voided_by IS NULL OR voided_by = '')",
    ) + _count(
        store,
        "SELECT COUNT(*) FROM payments WHERE voided_at IS NOT NULL"
        " AND (voided_by IS NULL OR voided_by = '')",
    )
    if duplicates or voided_missing:
        return Check(
            "balance_sanity",
            "fail",
            f"{duplicates} duplicate sourced charge group(s),"
            f" {voided_missing} voided row(s) missing voided_by",
        )
    negative = store.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(balance), 0) AS total FROM ("
        " SELECT"
        "  (SELECT COALESCE(SUM(amount_cents), 0) FROM charges"
        "   WHERE charges.member_id = members.id AND voided_at IS NULL)"
        "  - (SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
        "   WHERE payments.member_id = members.id AND voided_at IS NULL)"
        "  AS balance FROM members) WHERE balance < 0"
    )
    count = int(negative["n"]) if negative else 0
    total = int(negative["total"]) if negative else 0
    if count:
        return Check(
            "balance_sanity",
            "warn",
            f"{count} member(s) in credit, {total} cents total",
        )
    return Check("balance_sanity", "ok", "no duplicates, no members in credit")


def _audit(store: Store) -> Check:
    blank = _count(store, "SELECT COUNT(*) FROM audit_log WHERE actor = ''")
    total = _count(store, "SELECT COUNT(*) FROM audit_log")
    if blank:
        return Check("audit_trail", "warn", f"{blank} audit row(s) with blank actor")
    return Check("audit_trail", "ok", f"{total} audit row(s)")


def _kiln_maintenance(store: Store) -> Check:

    health = all_kiln_health(store)
    overdue = [item.kiln_resource_id for item in health if item.status == "overdue"]
    due = [item.kiln_resource_id for item in health if item.status == "due_soon"]
    if overdue:
        return Check("kiln_maintenance", "warn", f"kilns overdue for element service: {overdue}")
    if due:
        return Check("kiln_maintenance", "warn", f"kilns due soon for service: {due}")
    return Check("kiln_maintenance", "ok", "no kiln overdue for element service")


def _purchase_orders(store: Store, today: str, stale_before: str) -> list[Check]:
    overdue = _example_ids(
        store,
        "SELECT id FROM purchase_orders WHERE status IN ('placed', 'partially_received')"
        " AND expected_on IS NOT NULL AND expected_on < ? ORDER BY id",
        (today,),
    )
    stale_drafts = _example_ids(
        store,
        "SELECT id FROM purchase_orders WHERE status = 'draft' AND created_at < ? ORDER BY id",
        (stale_before,),
    )
    orphan_lines = _count(
        store,
        "SELECT COUNT(*) FROM goods_receipt_lines WHERE stock_movement_id IS NULL",
    )
    checks = []
    checks.append(
        Check(
            "overdue_purchase_orders",
            "warn" if overdue else "ok",
            f"overdue purchase orders: {overdue}" if overdue else "none overdue",
        )
    )
    checks.append(
        Check(
            "stale_draft_orders",
            "warn" if stale_drafts else "ok",
            f"stale draft purchase orders: {stale_drafts}" if stale_drafts else "none stale",
        )
    )
    checks.append(
        Check(
            "receipt_stock_links",
            "fail" if orphan_lines else "ok",
            f"{orphan_lines} receipt line(s) without a stock movement"
            if orphan_lines
            else "every receipt line posts stock",
        )
    )
    return checks


def _commissions(store: Store, today: str, stale_before: str) -> list[Check]:
    overdue = _example_ids(
        store,
        "SELECT id FROM commissions"
        " WHERE status IN ('accepted', 'in_progress', 'ready')"
        " AND due_on IS NOT NULL AND due_on < ? ORDER BY id",
        (today,),
    )
    unpaid_refunds = _example_ids(
        store,
        "SELECT commission_id FROM commission_refunds WHERE paid_out_at IS NULL"
        " ORDER BY commission_id",
    )
    stale_ready = _example_ids(
        store,
        "SELECT id FROM commissions WHERE status = 'ready' AND ready_at < ? ORDER BY id",
        (stale_before,),
    )
    return [
        Check(
            "overdue_commissions",
            "warn" if overdue else "ok",
            f"overdue commissions: {overdue}" if overdue else "none overdue",
        ),
        Check(
            "unpaid_commission_refunds",
            "warn" if unpaid_refunds else "ok",
            f"refunds awaiting payout: {unpaid_refunds}"
            if unpaid_refunds
            else "no refunds awaiting payout",
        ),
        Check(
            "stale_ready_commissions",
            "warn" if stale_ready else "ok",
            f"ready but not delivered: {stale_ready}" if stale_ready else "none stale",
        ),
    ]


def _gift_promos(store: Store, moment: str) -> list[Check]:
    negative = _count(
        store,
        "SELECT COUNT(*) FROM (SELECT gift_card_id FROM gift_card_events"
        " GROUP BY gift_card_id HAVING SUM(amount_cents) < 0)",
    )
    expired_value = _count(
        store,
        "SELECT COUNT(*) FROM gift_cards gc WHERE gc.status = 'active'"
        " AND gc.expires_at IS NOT NULL AND gc.expires_at <= ?"
        " AND (SELECT COALESCE(SUM(amount_cents), 0) FROM gift_card_events e"
        " WHERE e.gift_card_id = gc.id) > 0",
        (moment,),
    )
    dead_value = _count(
        store,
        "SELECT COUNT(*) FROM gift_cards gc WHERE gc.status IN ('voided', 'replaced')"
        " AND (SELECT COALESCE(SUM(amount_cents), 0) FROM gift_card_events e"
        " WHERE e.gift_card_id = gc.id) != 0",
    )
    orphan_apps = _count(
        store,
        "SELECT COUNT(*) FROM promo_applications pa WHERE pa.released_at IS NULL"
        " AND pa.source_type = 'shop_sale' AND NOT EXISTS"
        " (SELECT 1 FROM shop_sales s WHERE s.id = pa.source_id"
        " AND s.status = 'completed')",
    )
    return [
        Check(
            "gift_card_balances",
            "fail" if negative else "ok",
            f"cards with negative ledger balance: {negative}"
            if negative
            else "no negative gift card balances",
        ),
        Check(
            "expired_gift_value",
            "warn" if expired_value else "ok",
            f"expired cards still holding value: {expired_value}; run expire-sweep"
            if expired_value
            else "no expired gift value awaiting sweep",
        ),
        Check(
            "dead_gift_value",
            "warn" if dead_value else "ok",
            f"voided/replaced cards holding trapped value: {dead_value}"
            if dead_value
            else "no value trapped on voided or replaced cards",
        ),
        Check(
            "promo_applications",
            "warn" if orphan_apps else "ok",
            f"live promo applications on voided sales: {orphan_apps}"
            if orphan_apps
            else "promo applications consistent",
        ),
    ]


def _exhibitions(store: Store, moment: str) -> list[Check]:
    stale_open = _count(
        store,
        "SELECT COUNT(*) FROM exhibitions WHERE status = 'open' AND ends_at <= ?",
        (moment,),
    )
    unpaid = _count(
        store,
        "SELECT COUNT(*) FROM exhibition_sales"
        " WHERE payout_status = 'owed' AND returned_at IS NULL",
    )
    return [
        Check(
            "stale_exhibitions",
            "warn" if stale_open else "ok",
            f"open exhibitions past their window: {stale_open}; close them"
            if stale_open
            else "no stale open exhibitions",
        ),
        Check(
            "exhibition_payouts",
            "warn" if unpaid else "ok",
            f"exhibition sales with maker unpaid: {unpaid}"
            if unpaid
            else "exhibition makers paid up",
        ),
    ]


def _kiln_duty(store: Store, moment: datetime) -> Check:

    gaps = uncovered_loads(store, now=moment, days=7)
    return Check(
        "kiln_duty_coverage",
        "warn" if gaps else "ok",
        f"kiln loads without technician cover in 7 days: {len(gaps)}"
        if gaps
        else "kiln loads have technician cover",
    )


def run_doctor(
    store: Store, *, stale_days: int = 30, now: datetime | None = None
) -> dict[str, object]:
    if stale_days < 0:
        raise ValidationError("stale-days must not be negative")
    moment = now or now_utc()
    checks: list[Check] = [
        _integrity(store),
        _foreign_keys(store),
        _schema(store),
        _journal_mode(store),
        *_file_checks(store),
        _table_counts(store),
        *_stale(store, format_instant(moment)),
        _stranded(store, format_instant(moment - timedelta(days=stale_days))),
        _balances(store),
        _audit(store),
        _kiln_maintenance(store),
        *_purchase_orders(
            store,
            moment.date().isoformat(),
            format_instant(moment - timedelta(days=stale_days)),
        ),
        *_commissions(
            store,
            moment.date().isoformat(),
            format_instant(moment - timedelta(days=stale_days)),
        ),
        *_gift_promos(store, format_instant(moment)),
        *_exhibitions(store, format_instant(moment)),
        _kiln_duty(store, moment),
    ]
    failed = sum(1 for check in checks if check.status == "fail")
    warned = sum(1 for check in checks if check.status == "warn")
    status = "fail" if failed else "warn" if warned else "ok"
    return {
        "status": status,
        "checks": [check.to_dict() for check in checks],
        "checks_failed": failed,
        "checks_warned": warned,
        "database": str(store.path),
        "schema_version": store.schema_version(),
        "expected_schema_version": store.expected_schema_version(),
    }
