"""Custom commissions: quoted work for a client member.

Lifecycle: quoted -> accepted -> in_progress -> ready -> delivered,
or cancelled with a settlement. Terms (deposit, nonrefundable share,
cancellation fee) snapshot at creation. Money moves through billing:
deposit charged at acceptance, milestones when completed, the
remainder at ready, so billed equals the total at delivery.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.money import apply_percent
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_date

STATUSES = ("quoted", "accepted", "in_progress", "ready", "delivered", "cancelled")
OPEN_STATUSES = ("quoted", "accepted", "in_progress", "ready")
DISPOSITIONS = ("returned_as_is", "studio_keeps", "discard", "client_abandons")


@dataclass(frozen=True)
class Commission:
    id: int
    client_member_id: int
    maker_member_id: int | None
    title: str
    description: str
    quantity: int
    status: str
    total_price_cents: int
    deposit_percent: int
    deposit_due_cents: int
    nonrefundable_deposit_percent: int
    cancellation_fee_percent: int
    cancellation_terms: str
    due_on: str | None
    clay_body: str
    glaze_notes: str
    notes: str
    accepted_at: str | None
    deposit_waived_at: str | None
    ready_at: str | None
    delivered_at: str | None
    cancelled_at: str | None
    cancel_reason: str | None
    piece_disposition: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "client_member_id": self.client_member_id,
            "maker_member_id": self.maker_member_id,
            "title": self.title,
            "description": self.description,
            "quantity": self.quantity,
            "status": self.status,
            "total_price_cents": self.total_price_cents,
            "deposit_percent": self.deposit_percent,
            "deposit_due_cents": self.deposit_due_cents,
            "nonrefundable_deposit_percent": self.nonrefundable_deposit_percent,
            "cancellation_fee_percent": self.cancellation_fee_percent,
            "cancellation_terms": self.cancellation_terms,
            "due_on": self.due_on,
            "clay_body": self.clay_body,
            "glaze_notes": self.glaze_notes,
            "notes": self.notes,
            "accepted_at": self.accepted_at,
            "deposit_waived_at": self.deposit_waived_at,
            "ready_at": self.ready_at,
            "delivered_at": self.delivered_at,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
            "piece_disposition": self.piece_disposition,
        }


def _from_row(row: sqlite3.Row) -> Commission:
    return Commission(
        id=int(row["id"]),
        client_member_id=int(row["client_member_id"]),
        maker_member_id=row["maker_member_id"],
        title=str(row["title"]),
        description=str(row["description"]),
        quantity=int(row["quantity"]),
        status=str(row["status"]),
        total_price_cents=int(row["total_price_cents"]),
        deposit_percent=int(row["deposit_percent"]),
        deposit_due_cents=int(row["deposit_due_cents"]),
        nonrefundable_deposit_percent=int(row["nonrefundable_deposit_percent"]),
        cancellation_fee_percent=int(row["cancellation_fee_percent"]),
        cancellation_terms=str(row["cancellation_terms"]),
        due_on=row["due_on"],
        clay_body=str(row["clay_body"]),
        glaze_notes=str(row["glaze_notes"]),
        notes=str(row["notes"]),
        accepted_at=row["accepted_at"],
        deposit_waived_at=row["deposit_waived_at"],
        ready_at=row["ready_at"],
        delivered_at=row["delivered_at"],
        cancelled_at=row["cancelled_at"],
        cancel_reason=row["cancel_reason"],
        piece_disposition=row["piece_disposition"],
    )


def get_commission(store: Store, commission_id: int) -> Commission:
    return _from_row(get_or_404(store, "commission", commission_id))


def _check_percent(name: str, value: int) -> None:
    if not 0 <= value <= 100:
        raise ValidationError(f"{name} must be between 0 and 100, got {value}")


def create_commission(
    store: Store,
    client_member_id: int,
    *,
    title: str,
    total_price_cents: int,
    actor: str,
    maker_member_id: int | None = None,
    description: str = "",
    quantity: int = 1,
    deposit_percent: int = 50,
    nonrefundable_deposit_percent: int = 0,
    cancellation_fee_percent: int = 0,
    cancellation_terms: str = "",
    due_on: str | None = None,
    clay_body: str = "",
    glaze_notes: str = "",
    notes: str = "",
) -> Commission:
    actor = require_actor(actor)
    cleaned_title = " ".join(title.split())
    if not cleaned_title:
        raise ValidationError("commission title must not be blank")
    if total_price_cents <= 0:
        raise ValidationError("total price must be positive")
    if quantity < 1:
        raise ValidationError("quantity must be at least 1")
    _check_percent("deposit_percent", deposit_percent)
    _check_percent("nonrefundable_deposit_percent", nonrefundable_deposit_percent)
    _check_percent("cancellation_fee_percent", cancellation_fee_percent)
    due = parse_date(due_on, field="due_on") if due_on is not None else None
    stamp = format_instant(now_utc())
    with store.transaction():
        client = get_member(store, client_member_id)
        if client.status == "left":
            raise ConflictError(
                f"member {client_member_id} has left and cannot commission work",
                details={"member_id": client_member_id, "status": client.status},
            )
        if maker_member_id is not None:
            get_member(store, maker_member_id)
        cursor = store.execute(
            "INSERT INTO commissions (client_member_id, maker_member_id, title,"
            " description, quantity, status, total_price_cents, deposit_percent,"
            " deposit_due_cents, nonrefundable_deposit_percent,"
            " cancellation_fee_percent, cancellation_terms, due_on, clay_body,"
            " glaze_notes, notes, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'quoted', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                client_member_id,
                maker_member_id,
                cleaned_title,
                description,
                quantity,
                total_price_cents,
                deposit_percent,
                apply_percent(total_price_cents, deposit_percent),
                nonrefundable_deposit_percent,
                cancellation_fee_percent,
                cancellation_terms,
                due,
                clay_body,
                glaze_notes,
                notes,
                actor,
                stamp,
                stamp,
            ),
        )
        commission_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="commission.created",
            entity="commission",
            entity_id=commission_id,
            detail={"client_member_id": client_member_id, "title": cleaned_title},
        )
        return get_commission(store, commission_id)


def list_commissions(
    store: Store,
    *,
    status: str | None = None,
    client_member_id: int | None = None,
    maker_member_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Commission]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    builder = builder.eq("client_member_id", client_member_id)
    builder = builder.eq("maker_member_id", maker_member_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM commissions{builder.where()} ORDER BY id DESC{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def update_commission(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    title: str | None = None,
    total_price_cents: int | None = None,
    deposit_percent: int | None = None,
    due_on: str | None = None,
    clear_due_on: bool = False,
    maker_member_id: int | None = None,
    notes: str | None = None,
    glaze_notes: str | None = None,
) -> Commission:
    """Price/terms editable while quoted only; after acceptance only
    due date, maker and notes may change."""
    actor = require_actor(actor)
    with store.transaction():
        current = get_commission(store, commission_id)
        quoted = current.status == "quoted"
        if not quoted and (
            title is not None or total_price_cents is not None or deposit_percent is not None
        ):
            raise ConflictError(
                f"commission {commission_id} is {current.status};"
                " price and terms are frozen at acceptance",
                details={"commission_id": commission_id, "status": current.status},
            )
        if current.status in ("delivered", "cancelled"):
            raise ConflictError(
                f"commission {commission_id} is {current.status} and cannot be edited",
                details={"commission_id": commission_id, "status": current.status},
            )
        total = current.total_price_cents if total_price_cents is None else total_price_cents
        if total <= 0:
            raise ValidationError("total price must be positive")
        percent = current.deposit_percent if deposit_percent is None else deposit_percent
        _check_percent("deposit_percent", percent)
        cleaned_title = current.title if title is None else " ".join(title.split())
        if not cleaned_title:
            raise ValidationError("commission title must not be blank")
        due = parse_date(due_on, field="due_on") if due_on is not None else None
        if maker_member_id is not None:
            get_member(store, maker_member_id)
        store.execute(
            "UPDATE commissions SET title = ?, total_price_cents = ?,"
            " deposit_percent = ?, deposit_due_cents = ?, due_on = ?,"
            " maker_member_id = ?, notes = ?, glaze_notes = ?, updated_at = ?"
            " WHERE id = ?",
            (
                cleaned_title,
                total,
                percent,
                apply_percent(total, percent),
                None if clear_due_on else (current.due_on if due is None else due),
                current.maker_member_id if maker_member_id is None else maker_member_id,
                current.notes if notes is None else notes,
                current.glaze_notes if glaze_notes is None else glaze_notes,
                format_instant(now_utc()),
                commission_id,
            ),
        )
        store.audit(
            actor=actor,
            action="commission.updated",
            entity="commission",
            entity_id=commission_id,
            detail={},
        )
        return get_commission(store, commission_id)


def accept_commission(store: Store, commission_id: int, *, actor: str) -> Commission:
    """Accept a quote: terms freeze and the deposit is charged."""
    actor = require_actor(actor)
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "quoted":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only quoted commissions can be accepted",
                details={"commission_id": commission_id, "status": commission.status},
            )
        row = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total"
            " FROM commission_milestones WHERE commission_id = ? AND status != 'waived'",
            (commission_id,),
        )
        milestones = int(row["total"]) if row is not None else 0
        if milestones > commission.total_price_cents - commission.deposit_due_cents:
            raise ConflictError(
                "milestones plus deposit exceed the total price",
                details={"commission_id": commission_id, "milestones_cents": milestones},
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'accepted', accepted_at = ?,"
            " updated_at = ? WHERE id = ?",
            (stamp, stamp, commission_id),
        )
        if commission.deposit_due_cents > 0:
            create_charge(
                store,
                member_id=commission.client_member_id,
                kind="commission",
                amount_cents=commission.deposit_due_cents,
                description=f"Commission deposit: {commission.title}",
                actor=actor,
                source_type="commission",
                source_id=commission_id,
            )
        store.audit(
            actor=actor,
            action="commission.accepted",
            entity="commission",
            entity_id=commission_id,
            detail={"deposit_due_cents": commission.deposit_due_cents},
        )
        return get_commission(store, commission_id)


def start_commission(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    waive_deposit: bool = False,
    waiver_reason: str = "",
) -> Commission:
    """Start work: deposit must be paid, or explicitly waived."""
    actor = require_actor(actor)
    if waive_deposit and not waiver_reason.strip():
        raise ValidationError("waiving the deposit requires a reason")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "accepted":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only accepted commissions can start",
                details={"commission_id": commission_id, "status": commission.status},
            )
        row = store.one(
            "SELECT COALESCE(SUM(p.amount_cents), 0) AS total"
            " FROM commission_payment_links l JOIN payments p ON p.id = l.payment_id"
            " WHERE l.commission_id = ? AND l.role = 'deposit'"
            " AND p.voided_at IS NULL",
            (commission_id,),
        )
        deposit_paid = int(row["total"]) if row is not None else 0
        stamp = format_instant(now_utc())
        if deposit_paid < commission.deposit_due_cents:
            if not waive_deposit:
                raise ConflictError(
                    "deposit is not paid in full; work cannot start",
                    details={
                        "commission_id": commission_id,
                        "deposit_due_cents": commission.deposit_due_cents,
                        "deposit_paid_cents": deposit_paid,
                    },
                )
            store.execute(
                "UPDATE commissions SET deposit_waived_at = ?,"
                " deposit_waiver_reason = ? WHERE id = ?",
                (stamp, waiver_reason.strip(), commission_id),
            )
        store.execute(
            "UPDATE commissions SET status = 'in_progress', updated_at = ? WHERE id = ?",
            (stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.started",
            entity="commission",
            entity_id=commission_id,
            detail={"deposit_waived": waive_deposit},
        )
        return get_commission(store, commission_id)


def billed_cents(store: Store, commission_id: int) -> int:
    """Non-voided commission charges: deposit, milestones, final,
    cancellation settlement and refund adjustment."""
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM charges"
        " WHERE voided_at IS NULL AND kind IN ('commission', 'adjustment')"
        " AND ((source_type = 'commission' AND source_id = ?)"
        "   OR (source_type = 'commission_final' AND source_id = ?)"
        "   OR (source_type = 'commission_cancellation' AND source_id = ?)"
        "   OR (source_type = 'commission_refund_payout' AND source_id = ?)"
        "   OR id IN (SELECT charge_id FROM commission_milestones"
        "             WHERE commission_id = ? AND charge_id IS NOT NULL)"
        "   OR id IN (SELECT adjustment_charge_id FROM commission_refunds"
        "             WHERE commission_id = ?"
        "             AND adjustment_charge_id IS NOT NULL))",
        (commission_id,) * 6,
    )
    return int(row["total"]) if row is not None else 0


def paid_cents(store: Store, commission_id: int) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(p.amount_cents), 0) AS total"
        " FROM commission_payment_links l JOIN payments p ON p.id = l.payment_id"
        " WHERE l.commission_id = ? AND p.voided_at IS NULL",
        (commission_id,),
    )
    return int(row["total"]) if row is not None else 0


def mark_ready(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    allow_short: bool = False,
    short_reason: str = "",
) -> Commission:
    """Mark ready: milestones settled, pieces present, final charge
    brings billed to exactly the total."""
    actor = require_actor(actor)
    if allow_short and not short_reason.strip():
        raise ValidationError("delivering short requires a reason")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "in_progress":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only in-progress work can be marked ready",
                details={"commission_id": commission_id, "status": commission.status},
            )
        pending = store.one(
            "SELECT COUNT(*) AS n FROM commission_milestones"
            " WHERE commission_id = ? AND status = 'pending'",
            (commission_id,),
        )
        if pending is not None and int(pending["n"]) > 0:
            raise ConflictError(
                "milestones are still pending; complete or waive them first",
                details={"commission_id": commission_id, "pending": int(pending["n"])},
            )
        linked = store.one(
            "SELECT COUNT(*) AS n FROM commission_pieces cp"
            " JOIN pieces p ON p.id = cp.piece_id"
            " WHERE cp.commission_id = ? AND cp.unlinked_at IS NULL"
            " AND p.state = 'ready'",
            (commission_id,),
        )
        linked_count = int(linked["n"]) if linked is not None else 0
        if linked_count < commission.quantity and not allow_short:
            raise ConflictError(
                f"only {linked_count} of {commission.quantity} pieces are ready",
                details={"commission_id": commission_id, "ready_pieces": linked_count},
            )
        final_cents = commission.total_price_cents - billed_cents(store, commission_id)
        if final_cents > 0:
            create_charge(
                store,
                member_id=commission.client_member_id,
                kind="commission",
                amount_cents=final_cents,
                description=f"Commission final balance: {commission.title}",
                actor=actor,
                source_type="commission_final",
                source_id=commission_id,
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'ready', ready_at = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.ready",
            entity="commission",
            entity_id=commission_id,
            detail={"final_cents": final_cents, "allow_short": allow_short},
        )
        return get_commission(store, commission_id)


def deliver_commission(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    allow_balance_due: bool = False,
    note: str = "",
) -> Commission:
    """Hand over: balance must be settled (or audited override) and
    ready pieces move to picked_up in the same transaction."""
    actor = require_actor(actor)
    if allow_balance_due and not note.strip():
        raise ValidationError("delivering with a balance due requires a note")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "ready":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only ready commissions can be delivered",
                details={"commission_id": commission_id, "status": commission.status},
            )
        billed = billed_cents(store, commission_id)
        paid = paid_cents(store, commission_id)
        if billed - paid > 0 and not allow_balance_due:
            raise ConflictError(
                "balance is still due; delivery is blocked",
                details={"commission_id": commission_id, "balance_due_cents": billed - paid},
            )
        piece_rows = store.all(
            "SELECT piece_id FROM commission_pieces WHERE commission_id = ?"
            " AND unlinked_at IS NULL ORDER BY id",
            (commission_id,),
        )
        not_picked_up: list[int] = []
        for row in piece_rows:
            piece = get_piece(store, int(row["piece_id"]))
            if piece.state == "ready":
                transition_piece(
                    store, piece.id, "picked_up", actor=actor, note="commission delivery"
                )
            else:
                not_picked_up.append(piece.id)
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'delivered', delivered_at = ?,"
            " delivery_note = ?, updated_at = ? WHERE id = ?",
            (stamp, note, stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.delivered",
            entity="commission",
            entity_id=commission_id,
            detail={
                "balance_due_cents": billed - paid,
                "override": allow_balance_due,
                "not_picked_up_piece_ids": not_picked_up,
            },
        )
        return get_commission(store, commission_id)
