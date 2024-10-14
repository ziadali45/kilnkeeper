from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.store import Store
from kilnkeeper.suppliers import create_supplier, get_supplier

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
