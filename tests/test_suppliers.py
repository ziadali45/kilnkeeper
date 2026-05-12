from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.materials import create_material
from kilnkeeper.store import Store
from kilnkeeper.suppliers import (
    create_supplier,
    deactivate_supplier,
    get_supplier,
    latest_quote,
    list_quotes,
    list_suppliers,
    reactivate_supplier,
    record_quote,
    update_supplier,
)

ACTOR = "desk"


def test_create_and_get_supplier(memory_store: Store) -> None:
    supplier = create_supplier(
        memory_store,
        name="  Clay   Works ",
        actor=ACTOR,
        contact_name="Jo",
        email="JO@Example.org",
        lead_time_days=7,
        payment_terms_days=30,
    )
    assert supplier.name == "Clay Works"
    assert supplier.email == "jo@example.org"
    assert supplier.status == "active"
    assert get_supplier(memory_store, supplier.id) == supplier
    assert supplier.to_dict()["lead_time_days"] == 7


def test_supplier_name_clash_case_insensitive(memory_store: Store) -> None:
    first = create_supplier(memory_store, name="Clay Works", actor=ACTOR)
    with pytest.raises(ConflictError) as caught:
        create_supplier(memory_store, name="clay works", actor=ACTOR)
    assert caught.value.details == {"supplier_id": first.id}


def test_supplier_validation(memory_store: Store) -> None:
    with pytest.raises(ValidationError):
        create_supplier(memory_store, name="  ", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_supplier(memory_store, name="Clay", actor=ACTOR, email="not-an-email")
    with pytest.raises(ValidationError):
        create_supplier(memory_store, name="Clay", actor=ACTOR, lead_time_days=-1)
    with pytest.raises(NotFoundError):
        get_supplier(memory_store, 999)


def test_list_update_deactivate_supplier(memory_store: Store) -> None:
    clay = create_supplier(memory_store, name="Clay Works", actor=ACTOR)
    create_supplier(memory_store, name="Ash Supply", actor=ACTOR)
    assert [s.name for s in list_suppliers(memory_store)] == ["Ash Supply", "Clay Works"]
    updated = update_supplier(memory_store, clay.id, actor=ACTOR, lead_time_days=14, email="")
    assert updated.lead_time_days == 14
    assert updated.email is None
    assert deactivate_supplier(memory_store, clay.id, actor=ACTOR).status == "inactive"
    # Idempotent: second deactivation is a no-op success.
    assert deactivate_supplier(memory_store, clay.id, actor=ACTOR).status == "inactive"
    assert [s.name for s in list_suppliers(memory_store, status="inactive")] == ["Clay Works"]
    assert reactivate_supplier(memory_store, clay.id, actor=ACTOR).status == "active"
    with pytest.raises(ValidationError):
        list_suppliers(memory_store, status="gone")


def test_quotes_latest_and_expiry(memory_store: Store) -> None:
    supplier = create_supplier(memory_store, name="Clay Works", actor=ACTOR)
    material = create_material(memory_store, name="Stoneware clay", actor=ACTOR)
    record_quote(
        memory_store,
        supplier.id,
        material.id,
        unit_cost_cents_per_kg=120,
        actor=ACTOR,
        quoted_on="2026-01-01",
        expires_on="2026-03-01",
    )
    record_quote(
        memory_store,
        supplier.id,
        material.id,
        unit_cost_cents_per_kg=135,
        actor=ACTOR,
        quoted_on="2026-02-01",
    )
    assert len(list_quotes(memory_store, supplier_id=supplier.id)) == 2
    latest = latest_quote(memory_store, supplier.id, material.id, on="2026-02-15")
    assert latest is not None and latest.unit_cost_cents_per_kg == 135
    earlier = latest_quote(memory_store, supplier.id, material.id, on="2026-01-15")
    assert earlier is not None and earlier.unit_cost_cents_per_kg == 120
    assert latest_quote(memory_store, supplier.id, material.id, on="2025-12-31") is None
    with pytest.raises(ValidationError):
        record_quote(
            memory_store,
            supplier.id,
            material.id,
            unit_cost_cents_per_kg=-1,
            actor=ACTOR,
        )
    with pytest.raises(ValidationError):
        record_quote(
            memory_store,
            supplier.id,
            material.id,
            unit_cost_cents_per_kg=100,
            actor=ACTOR,
            quoted_on="2026-02-01",
            expires_on="2026-01-01",
        )


def test_list_suppliers_pagination(memory_store: Store) -> None:
    for name in ("Alpha", "Beta", "Gamma"):
        create_supplier(memory_store, name=name, actor=ACTOR)
    page = list_suppliers(memory_store, limit=2, offset=0)
    assert [supplier.name for supplier in page] == ["Alpha", "Beta"]
    rest = list_suppliers(memory_store, limit=2, offset=2)
    assert [supplier.name for supplier in rest] == ["Gamma"]
