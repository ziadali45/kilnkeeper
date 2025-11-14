"""Notification generators: scan current state, queue what's due.

Explicit and idempotent — no hooks in booking/load code, so a missed
generate is recoverable and a wedged booking transaction is not.
Re-running is always safe (dedupe keys). Opted-out members are
skipped and counted, never written as suppressed rows, so opting
back in lets the next generate pick the event up. Still-queued
generated rows whose source no longer matches are cancelled as
stale; exported rows are left alone and counted for the desk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.errors import ValidationError, require_actor
from kilnkeeper.money import format_cents
from kilnkeeper.notifications import KINDS, is_opted_out
from kilnkeeper.notify_outbox import enqueue_message
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

GENERATED_KINDS = tuple(kind for kind in KINDS if kind != "manual")


@dataclass
class GenerateReport:
    created: int = 0
    existing: int = 0
    skipped_opted_out: int = 0
    skipped_no_recipient: int = 0
    cancelled_stale: int = 0
    stale_exported: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)
    dry_run: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "created": self.created,
            "existing": self.existing,
            "skipped_opted_out": self.skipped_opted_out,
            "skipped_no_recipient": self.skipped_no_recipient,
            "cancelled_stale": self.cancelled_stale,
            "stale_exported": self.stale_exported,
            "by_kind": self.by_kind,
            "dry_run": self.dry_run,
        }


class _Generator:
    def __init__(self, store: Store, actor: str, moment: datetime, dry_run: bool) -> None:
        self.store = store
        self.actor = actor
        self.moment = moment
        self.report = GenerateReport(dry_run=dry_run)
        self.live_keys: set[str] = set()

    def offer(
        self,
        *,
        member_id: int,
        kind: str,
        dedupe_key: str,
        variables: dict[str, object],
        source_type: str,
        source_id: int,
    ) -> None:
        self.live_keys.add(dedupe_key)
        if is_opted_out(self.store, member_id, kind, "email"):
            self.report.skipped_opted_out += 1
            return
        member = self.store.one("SELECT email, status FROM members WHERE id = ?", (member_id,))
        if member is None or not str(member["email"]).strip():
            self.report.skipped_no_recipient += 1
            return
        if member["status"] == "left" and kind != "overdue_balance":
            self.report.skipped_no_recipient += 1
            return
        if self.report.dry_run:
            prior = self.store.one(
                "SELECT id FROM notification_outbox WHERE dedupe_key = ?", (dedupe_key,)
            )
            if prior is None:
                self.report.created += 1
                self.report.by_kind[kind] = self.report.by_kind.get(kind, 0) + 1
            else:
                self.report.existing += 1
            return
        message = enqueue_message(
            self.store,
            member_id=member_id,
            kind=kind,
            dedupe_key=dedupe_key,
            actor=self.actor,
            variables=variables,
            source_type=source_type,
            source_id=source_id,
            now=self.moment,
        )
        if message.created:
            self.report.created += 1
            self.report.by_kind[kind] = self.report.by_kind.get(kind, 0) + 1
        else:
            self.report.existing += 1

    def cancel_stale(self, kinds: tuple[str, ...]) -> None:
        placeholders = ", ".join("?" for _ in kinds)
        rows = self.store.all(
            "SELECT id, dedupe_key, status FROM notification_outbox"
            f" WHERE kind IN ({placeholders}) AND status IN ('queued', 'exported')"
            " AND source_type IS NOT NULL",
            list(kinds),
        )
        for row in rows:
            if str(row["dedupe_key"]) in self.live_keys:
                continue
            if str(row["status"]) == "exported":
                self.report.stale_exported += 1
                continue
            self.report.cancelled_stale += 1
            if not self.report.dry_run:
                self.store.execute(
                    "UPDATE notification_outbox SET status = 'cancelled',"
                    " updated_at = ? WHERE id = ?",
                    (format_instant(self.moment), int(row["id"])),
                )
                self.store.audit(
                    actor=self.actor,
                    action="notify.cancelled",
                    entity="notification_outbox",
                    entity_id=int(row["id"]),
                    detail={"reason": "stale_source"},
                )


def _booking_reminders(gen: _Generator, lead_hours: int) -> None:
    horizon = gen.moment + timedelta(hours=lead_hours)
    for row in gen.store.all(
        "SELECT b.id, b.member_id, b.starts_at, b.ends_at, r.name AS resource_name"
        " FROM bookings b JOIN resources r ON r.id = b.resource_id"
        " WHERE b.status = 'confirmed' AND b.starts_at > ? AND b.starts_at <= ?"
        " ORDER BY b.starts_at, b.id",
        (format_instant(gen.moment), format_instant(horizon)),
    ):
        gen.offer(
            member_id=int(row["member_id"]),
            kind="booking_reminder",
            dedupe_key=f"booking:{int(row['id'])}:reminder:{row['starts_at']}",
            variables={
                "resource_name": str(row["resource_name"]),
                "starts_at": str(row["starts_at"]),
                "ends_at": str(row["ends_at"]),
                "booking_id": int(row["id"]),
            },
            source_type="booking",
            source_id=int(row["id"]),
        )


def _piece_ready(gen: _Generator) -> None:
    for row in gen.store.all(
        "SELECT p.id, p.member_id, p.title,"
        " (SELECT MAX(e.id) FROM piece_events e"
        "  WHERE e.piece_id = p.id AND e.to_state = 'ready') AS event_id,"
        " (SELECT e.created_at FROM piece_events e"
        "  WHERE e.piece_id = p.id AND e.to_state = 'ready'"
        "  ORDER BY e.id DESC LIMIT 1) AS ready_since"
        " FROM pieces p WHERE p.state = 'ready' ORDER BY p.id"
    ):
        if row["event_id"] is None:
            continue
        gen.offer(
            member_id=int(row["member_id"]),
            kind="piece_ready",
            dedupe_key=f"piece:{int(row['id'])}:ready:{int(row['event_id'])}",
            variables={
                "piece_title": str(row["title"]),
                "piece_id": int(row["id"]),
                "ready_since": str(row["ready_since"]),
            },
            source_type="piece",
            source_id=int(row["id"]),
        )


def _waitlist_offers(gen: _Generator) -> None:
    for row in gen.store.all(
        "SELECT w.id, w.member_id, w.starts_at, w.ends_at, w.offer_expires_at,"
        " r.name AS resource_name FROM waitlist_entries w"
        " JOIN resources r ON r.id = w.resource_id"
        " WHERE w.status = 'offered' ORDER BY w.id"
    ):
        gen.offer(
            member_id=int(row["member_id"]),
            kind="waitlist_offer",
            dedupe_key=f"waitlist:{int(row['id'])}:offer:{row['offer_expires_at']}",
            variables={
                "resource_name": str(row["resource_name"]),
                "starts_at": str(row["starts_at"]),
                "ends_at": str(row["ends_at"]),
                "offer_expires_at": str(row["offer_expires_at"]),
                "waitlist_entry_id": int(row["id"]),
            },
            source_type="waitlist_entry",
            source_id=int(row["id"]),
        )


def _membership_expiring(gen: _Generator, within_days: int) -> None:
    horizon = gen.moment + timedelta(days=within_days)
    for row in gen.store.all(
        "SELECT p.id, p.member_id, p.ends_at, p.grace_days, pl.name AS plan_name"
        " FROM membership_periods p JOIN membership_plans pl ON pl.id = p.plan_id"
        " WHERE p.status = 'active' AND p.ends_at > ? AND p.ends_at <= ?"
        " ORDER BY p.ends_at, p.id",
        (format_instant(gen.moment - timedelta(days=30)), format_instant(horizon)),
    ):
        gen.offer(
            member_id=int(row["member_id"]),
            kind="membership_expiring",
            dedupe_key=f"membership:{int(row['id'])}:expiring:{row['ends_at']}",
            variables={
                "plan_name": str(row["plan_name"]),
                "ends_at": str(row["ends_at"]),
                "grace_days": int(row["grace_days"]),
                "membership_period_id": int(row["id"]),
            },
            source_type="membership_period",
            source_id=int(row["id"]),
        )


def _aged_balances(
    gen: _Generator, *, grace_days: int, quiet_days: int, min_balance_cents: int
) -> None:
    """Aged-balance heuristic: billing has no due dates, so this is
    balance outstanding with an old charge and no recent payment —
    labelled as such, never "past due since". Weekly dedupe caps it."""
    iso_year, iso_week, _ = gen.moment.isocalendar()
    for row in gen.store.all("SELECT id FROM members WHERE status != 'left' OR 1 ORDER BY id"):
        member_id = int(row["id"])
        balance = member_balance_cents(gen.store, member_id)
        if balance <= min_balance_cents:
            continue
        oldest = gen.store.one(
            "SELECT MIN(created_at) AS oldest FROM charges"
            " WHERE member_id = ? AND voided_at IS NULL AND amount_cents > 0",
            (member_id,),
        )
        if oldest is None or oldest["oldest"] is None:
            continue
        if str(oldest["oldest"]) > format_instant(gen.moment - timedelta(days=grace_days)):
            continue
        recent = gen.store.one(
            "SELECT id FROM payments WHERE member_id = ? AND voided_at IS NULL"
            " AND created_at > ? LIMIT 1",
            (member_id, format_instant(gen.moment - timedelta(days=quiet_days))),
        )
        if recent is not None:
            continue
        gen.offer(
            member_id=member_id,
            kind="overdue_balance",
            dedupe_key=f"member:{member_id}:balance:{iso_year}-W{iso_week:02d}",
            variables={
                "balance": format_cents(balance),
                "balance_cents": balance,
                "oldest_charge_at": str(oldest["oldest"]),
            },
            source_type="member",
            source_id=member_id,
        )


def generate_notifications(
    store: Store,
    *,
    actor: str = "",
    kind: str | None = None,
    lead_hours: int = 24,
    within_days: int = 14,
    grace_days: int = 14,
    quiet_days: int = 14,
    min_balance_cents: int = 1,
    dry_run: bool = False,
    now: datetime | None = None,
) -> GenerateReport:
    if kind is not None and kind not in GENERATED_KINDS:
        raise ValidationError(f"kind must be one of {GENERATED_KINDS}, got {kind!r}")
    if min(lead_hours, within_days, grace_days, quiet_days) < 0:
        raise ValidationError("generator windows must not be negative")
    if not dry_run:
        actor = require_actor(actor)
    kinds = (kind,) if kind else GENERATED_KINDS
    gen = _Generator(store, actor, now or now_utc(), dry_run)
    with store.transaction():
        if "booking_reminder" in kinds:
            _booking_reminders(gen, lead_hours)
        if "piece_ready" in kinds:
            _piece_ready(gen)
        if "waitlist_offer" in kinds:
            _waitlist_offers(gen)
        if "membership_expiring" in kinds:
            _membership_expiring(gen, within_days)
        if "overdue_balance" in kinds:
            _aged_balances(
                gen,
                grace_days=grace_days,
                quiet_days=quiet_days,
                min_balance_cents=min_balance_cents,
            )
        gen.cancel_stale(kinds)
        if not dry_run:
            store.audit(
                actor=actor,
                action="notify.generated",
                entity="notification_outbox",
                entity_id=0,
                detail={
                    "created": gen.report.created,
                    "existing": gen.report.existing,
                    "cancelled_stale": gen.report.cancelled_stale,
                },
            )
    return gen.report
