"""Shared query plumbing: get-by-id and filter-clause building.

Every entity module used to hand-roll the same two shapes — fetch one row
by id or raise :class:`NotFoundError`, and accumulate ``WHERE`` clauses
from optional filters. Those shapes live here once. Table and column
names only ever come from the closed allowlists below or from literal
strings in domain code; values are always bound parameters.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from kilnkeeper.errors import NotFoundError, ValidationError
from kilnkeeper.store import Store

# entity label -> (table, details key). Closed: adding an entity is a
# deliberate edit here, never a caller-supplied table name.
_ENTITIES: dict[str, tuple[str, str]] = {
    "member": ("members", "member_id"),
    "resource": ("resources", "resource_id"),
    "piece": ("pieces", "piece_id"),
    "booking": ("bookings", "booking_id"),
    "kiln load": ("kiln_loads", "load_id"),
    "firing program": ("firing_programs", "program_id"),
    "charge": ("charges", "charge_id"),
    "payment": ("payments", "payment_id"),
    "membership plan": ("membership_plans", "plan_id"),
    "membership period": ("membership_periods", "period_id"),
    "material": ("materials", "material_id"),
    "glaze recipe": ("glaze_recipes", "recipe_id"),
    "glaze batch": ("glaze_batches", "batch_id"),
    "glaze application": ("glaze_applications", "application_id"),
    "waitlist entry": ("waitlist_entries", "entry_id"),
    "booking series": ("booking_series", "series_id"),
    "instructor": ("instructors", "instructor_id"),
    "course": ("courses", "course_id"),
    "class offering": ("class_offerings", "offering_id"),
    "class session": ("class_sessions", "session_id"),
    "enrolment": ("enrolments", "enrolment_id"),
    "shop product": ("shop_products", "product_id"),
    "shop listing": ("shop_listings", "listing_id"),
    "shop sale": ("shop_sales", "sale_id"),
    "maker payout": ("maker_payouts", "payout_id"),
    "supplier": ("suppliers", "supplier_id"),
    "purchase order": ("purchase_orders", "purchase_order_id"),
    "commission": ("commissions", "commission_id"),
    "exhibition": ("exhibitions", "exhibition_id"),
    "exhibition entry": ("exhibition_entries", "entry_id"),
    "exhibition sale": ("exhibition_sales", "sale_id"),
    "staff": ("staff", "staff_id"),
    "staff shift": ("staff_shifts", "shift_id"),
    "rota template": ("rota_templates", "template_id"),
    "staff unavailability": ("staff_unavailability", "unavailability_id"),
    "firing queue entry": ("firing_queue_entries", "entry_id"),
    "notification": ("notification_outbox", "message_id"),
    "storage unit": ("storage_units", "unit_id"),
    "storage assignment": ("storage_assignments", "assignment_id"),
    "tool": ("tools", "tool_id"),
    "tool loan": ("tool_loans", "loan_id"),
    "payment plan": ("payment_plans", "plan_id"),
    "payment plan instalment": ("payment_plan_instalments", "instalment_id"),
}

_COLUMNS = frozenset(
    {
        "batch_id",
        "course_id",
        "enrolment_id",
        "instructor_id",
        "kiln_resource_id",
        "listing_id",
        "offering_id",
        "product_id",
        "sale_id",
        "session_id",
        "sku",
        "kind",
        "level",
        "member_id",
        "name",
        "piece_id",
        "resource_id",
        "state",
        "status",
        "supplier_id",
        "material_id",
        "purchase_order_id",
        "client_member_id",
        "maker_member_id",
        "room_resource_id",
        "exhibition_id",
        "payout_status",
        "staff_id",
        "role",
        "unit_id",
        "tool_id",
        "category",
    }
)


DEFAULT_LIMIT = 200
MAX_LIMIT = 1000


def page_clause(limit: int | None = None, offset: int = 0) -> tuple[str, tuple[int, int]]:
    """Validated ``LIMIT ? OFFSET ?`` suffix for list queries.

    Lists are bounded by default so a decade of studio history cannot be
    loaded into memory by one call; callers page with limit/offset.
    """
    effective = DEFAULT_LIMIT if limit is None else limit
    if not 1 <= effective <= MAX_LIMIT:
        raise ValidationError(f"limit must be between 1 and {MAX_LIMIT}, got {effective}")
    if offset < 0:
        raise ValidationError(f"offset must not be negative, got {offset}")
    return " LIMIT ? OFFSET ?", (effective, offset)


def get_or_404(store: Store, entity: str, row_id: int) -> sqlite3.Row:
    """Fetch one row by id, or raise the typed not-found error."""
    table, key = _ENTITIES[entity]
    row = store.one(f"SELECT * FROM {table} WHERE id = ?", (row_id,))
    if row is None:
        raise NotFoundError(f"no {entity} with id {row_id}", details={key: row_id})
    return row


class ClauseBuilder:
    """Accumulates allowlisted ``WHERE`` clauses with bound parameters."""

    def __init__(self) -> None:
        self._clauses: list[str] = []
        self.params: list[object] = []

    def eq(self, column: str, value: object) -> ClauseBuilder:
        """Add ``column = ?`` unless ``value`` is None (filter absent)."""
        if value is not None:
            self._check(column)
            self._clauses.append(f"{column} = ?")
            self.params.append(value)
        return self

    def choice(self, column: str, value: str | None, allowed: Sequence[str]) -> ClauseBuilder:
        """Add an equality filter after validating against ``allowed``."""
        if value is not None and value not in allowed:
            raise ValidationError(f"{column} must be one of {tuple(allowed)}, got {value!r}")
        return self.eq(column, value)

    def raw(self, clause: str, *params: object) -> ClauseBuilder:
        """Add a literal clause from domain code with bound parameters."""
        self._clauses.append(clause)
        self.params.extend(params)
        return self

    def where(self) -> str:
        if not self._clauses:
            return ""
        return f" WHERE {' AND '.join(self._clauses)}"

    @staticmethod
    def _check(column: str) -> None:
        if column not in _COLUMNS:
            raise ValidationError(f"filter column is not allowlisted: {column!r}")


def count_rows(store: Store, sql: str, params: tuple[object, ...] = ()) -> int:
    """Scalar count query; non-integer results read as zero."""
    value = store.scalar(sql, params)
    return value if isinstance(value, int) else 0
