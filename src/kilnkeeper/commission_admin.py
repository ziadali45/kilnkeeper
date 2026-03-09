"""Commission intake: create, list and update quoted work.

Split from :mod:`kilnkeeper.commissions` (lifecycle and billing);
``commissions`` re-exports these names.
"""

from __future__ import annotations

from kilnkeeper.commission_model import STATUSES, Commission, commission_from_row, get_commission
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.money import apply_percent
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_date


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
    if due is not None and due < now_utc().date().isoformat():
        raise ValidationError("due_on must not be in the past")
    stamp = format_instant(now_utc())
    with store.transaction():
        client = get_member(store, client_member_id)
        if client.status == "left":
            raise ConflictError(
                f"member {client_member_id} has left and cannot commission work",
                details={"member_id": client_member_id, "status": client.status},
            )
        if maker_member_id is not None:
            maker = get_member(store, maker_member_id)
            if maker.status == "left":
                raise ConflictError(f"maker {maker_member_id} has left the studio")
            if maker_member_id == client_member_id:
                raise ConflictError("the maker cannot commission themselves")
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
    return [commission_from_row(row) for row in rows]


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
            maker = get_member(store, maker_member_id)
            if maker.status == "left":
                raise ConflictError(f"maker {maker_member_id} has left the studio")
            if maker_member_id == current.client_member_id:
                raise ConflictError("the maker cannot commission themselves")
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
