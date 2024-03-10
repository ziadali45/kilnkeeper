import pytest

from kilnkeeper.errors import NotFoundError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.query import DEFAULT_LIMIT, MAX_LIMIT, ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store


def test_get_or_404_returns_row(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor="desk")
    row = get_or_404(memory_store, "member", member.id)
    assert row["email"] == "ada@example.org"


def test_get_or_404_raises_typed_error(memory_store: Store) -> None:
    with pytest.raises(NotFoundError) as caught:
        get_or_404(memory_store, "kiln load", 99)
    assert caught.value.details == {"load_id": 99}
    assert "no kiln load with id 99" in str(caught.value)


def test_clause_builder_skips_absent_filters() -> None:
    builder = ClauseBuilder().eq("member_id", None).choice("status", None, ("a",))
    assert builder.where() == ""
    assert builder.params == []


def test_clause_builder_builds_where_and_params() -> None:
    builder = (
        ClauseBuilder()
        .eq("member_id", 3)
        .choice("state", "ready", ("ready", "thrown"))
        .raw("starts_at < ?", "2026-03-02T00:00:00Z")
    )
    assert builder.where() == " WHERE member_id = ? AND state = ? AND starts_at < ?"
    assert builder.params == [3, "ready", "2026-03-02T00:00:00Z"]


def test_clause_builder_rejects_bad_choice_and_column() -> None:
    with pytest.raises(ValidationError):
        ClauseBuilder().choice("state", "levitating", ("ready",))
    with pytest.raises(ValidationError):
        ClauseBuilder().eq("email; DROP TABLE members", "x")


def test_page_clause_defaults_and_bounds() -> None:
    assert page_clause() == (" LIMIT ? OFFSET ?", (DEFAULT_LIMIT, 0))
    assert page_clause(10, 20) == (" LIMIT ? OFFSET ?", (10, 20))
    for bad in (0, -1, MAX_LIMIT + 1):
        with pytest.raises(ValidationError):
            page_clause(bad)
    with pytest.raises(ValidationError):
        page_clause(10, -1)
