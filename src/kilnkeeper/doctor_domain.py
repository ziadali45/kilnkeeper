"""Domain health checks for doctor: kilns, orders, commissions,
gift/promo liability, exhibitions and kiln-duty coverage.

Split from :mod:`kilnkeeper.doctor`, which keeps the structural
checks and the runner. Every check is aggregate SQL with bounded
example ids and no member PII; doctor reports, never repairs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.kiln_maintenance import all_kiln_health
from kilnkeeper.query import count_rows as _count
from kilnkeeper.shift_coverage import uncovered_loads
from kilnkeeper.store import Store


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def _example_ids(store: Store, sql: str, params: tuple[object, ...] = ()) -> list[int]:
    return [int(row["id"]) for row in store.all(sql, params)]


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


def _firing_queue(store: Store, moment: str, stale_before: str) -> list[Check]:
    stale_state = _count(
        store,
        "SELECT COUNT(*) FROM firing_queue_entries q JOIN pieces p ON p.id = q.piece_id"
        " WHERE q.status = 'waiting'"
        " AND p.state != CASE q.kind WHEN 'bisque' THEN 'trimmed' ELSE 'glazing' END",
    )
    orphaned = _count(
        store,
        "SELECT COUNT(*) FROM firing_queue_entries q"
        " LEFT JOIN kiln_loads l ON l.id = q.assigned_load_id"
        " WHERE q.status = 'assigned'"
        " AND (l.id IS NULL OR l.state IN ('cancelled', 'unloaded'))",
    )
    stale = _count(
        store,
        "SELECT COUNT(*) FROM firing_queue_entries WHERE status = 'waiting' AND enqueued_at <= ?",
        (stale_before,),
    )
    unswept = _count(
        store,
        "SELECT COUNT(*) FROM firing_queue_entries WHERE status = 'waiting'"
        " AND expires_at IS NOT NULL AND expires_at <= ?",
        (moment,),
    )
    oversize = _count(
        store,
        "SELECT COUNT(*) FROM firing_queue_entries q JOIN pieces p ON p.id = q.piece_id"
        " WHERE q.status = 'waiting' AND p.shelf_units > COALESCE("
        " (SELECT MAX(capacity) FROM resources"
        "  WHERE kind = 'kiln' AND status = 'in_service'), 0)",
    )
    failed = stale_state + orphaned
    warned = stale + unswept + oversize
    return [
        Check(
            "firing_queue_integrity",
            "fail" if failed else "ok",
            f"waiting entries in wrong piece state: {stale_state};"
            f" assigned to dead loads: {orphaned}"
            if failed
            else "firing queue entries are consistent",
        ),
        Check(
            "firing_queue_stale",
            "warn" if warned else "ok",
            f"stale waiting: {stale}; expired unswept: {unswept}; oversize: {oversize}"
            if warned
            else "no stale firing queue entries",
        ),
    ]


def _notifications(store: Store, moment: str, stale_before: str) -> list[Check]:
    sent_without_delivery = _count(
        store,
        "SELECT COUNT(*) FROM notification_outbox o WHERE o.status = 'sent'"
        " AND NOT EXISTS (SELECT 1 FROM notification_deliveries d"
        "  WHERE d.outbox_id = o.id AND d.outcome = 'sent')",
    )
    queued_stale = _count(
        store,
        "SELECT COUNT(*) FROM notification_outbox WHERE status = 'queued' AND created_at <= ?",
        (stale_before,),
    )
    exported_stale = _count(
        store,
        "SELECT COUNT(*) FROM notification_outbox WHERE status = 'exported'"
        " AND exported_at IS NOT NULL AND exported_at <= ?",
        (moment,),
    )
    repeated_failures = _count(
        store,
        "SELECT COUNT(*) FROM notification_outbox WHERE status = 'failed' AND attempt_count >= 3",
    )
    warned = queued_stale + exported_stale + repeated_failures
    return [
        Check(
            "notifications_integrity",
            "fail" if sent_without_delivery else "ok",
            f"sent messages with no delivery record: {sent_without_delivery}"
            if sent_without_delivery
            else "notification delivery records are consistent",
        ),
        Check(
            "notifications_stale",
            "warn" if warned else "ok",
            f"queued stale: {queued_stale}; exported unmarked: {exported_stale};"
            f" repeated failures: {repeated_failures}"
            if warned
            else "no stale notifications",
        ),
    ]


def _storage(store: Store, today: str) -> list[Check]:
    overdue = _example_ids(
        store,
        "SELECT id FROM storage_assignments WHERE status = 'active'"
        " AND ends_on < ? ORDER BY ends_on, id LIMIT 10",
        (today,),
    )
    stranded = _count(
        store,
        "SELECT COUNT(*) FROM storage_assignments a"
        " JOIN storage_units u ON u.id = a.unit_id"
        " WHERE a.status = 'active' AND u.status != 'active'",
    )
    return [
        Check(
            "storage_overdue",
            "warn" if overdue else "ok",
            f"overdue storage assignments: {overdue}"
            if overdue
            else "no overdue storage assignments",
        ),
        Check(
            "storage_integrity",
            "fail" if stranded else "ok",
            f"active assignments on non-active units: {stranded}"
            if stranded
            else "storage assignments sit on active units",
        ),
    ]


def _tools(store: Store, moment: str, stale_before: str) -> list[Check]:
    mismatched = _count(
        store,
        "SELECT COUNT(*) FROM tools t WHERE"
        " (t.status = 'on_loan' AND NOT EXISTS (SELECT 1 FROM tool_loans l"
        "  WHERE l.tool_id = t.id AND l.status = 'open'))"
        " OR (t.status != 'on_loan' AND EXISTS (SELECT 1 FROM tool_loans l"
        "  WHERE l.tool_id = t.id AND l.status = 'open'))",
    )
    overdue = _example_ids(
        store,
        "SELECT id FROM tool_loans WHERE status = 'open' AND due_at < ?"
        " ORDER BY due_at, id LIMIT 10",
        (moment,),
    )
    stale_service = _count(
        store,
        "SELECT COUNT(*) FROM tools WHERE status = 'out_of_service' AND updated_at <= ?",
        (stale_before,),
    )
    return [
        Check(
            "tool_integrity",
            "fail" if mismatched else "ok",
            f"tools whose status disagrees with open loans: {mismatched}"
            if mismatched
            else "tool status matches open loans",
        ),
        Check(
            "tool_overdue",
            "warn" if overdue or stale_service else "ok",
            f"overdue tool loans: {overdue}; stale out-of-service tools: {stale_service}"
            if overdue or stale_service
            else "no overdue tool loans or stale repairs",
        ),
    ]


def _payment_plans(store: Store, today: str) -> list[Check]:
    overdue = _example_ids(
        store,
        "SELECT i.id FROM payment_plan_instalments i"
        " JOIN payment_plans p ON p.id = i.plan_id"
        " WHERE p.status IN ('active', 'defaulted')"
        " AND i.cancelled_at IS NULL AND date(i.due_on, '+' || p.grace_days"
        " || ' days') < ? ORDER BY i.due_on, i.id LIMIT 10",
        (today,),
    )
    drift = _count(
        store,
        "SELECT COUNT(*) FROM payment_plans p"
        " WHERE p.status IN ('active', 'defaulted') AND ("
        "  SELECT COALESCE(SUM(i.amount_cents), 0)"
        "  FROM payment_plan_instalments i WHERE i.plan_id = p.id"
        " ) != p.total_cents",
    )
    return [
        Check(
            "payment_plan_integrity",
            "fail" if drift else "ok",
            f"live plans whose instalments do not sum to the total: {drift}"
            if drift
            else "plan instalments sum to plan totals",
        ),
        Check(
            "payment_plan_overdue",
            "warn" if overdue else "ok",
            f"overdue instalments past grace: {overdue}"
            if overdue
            else "no overdue instalments past grace",
        ),
    ]
