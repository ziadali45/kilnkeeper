import json

from kilnkeeper.importing import import_rows
from kilnkeeper.members import find_member_by_email, list_members
from kilnkeeper.store import Store
from kilnkeeper.transfer import parse_transfer

ACTOR = "desk"


def member_rows(text: str) -> list:
    return parse_transfer(text, "members", "csv")


def test_member_partial_success_report(memory_store: Store) -> None:
    rows = member_rows(
        "name,email,status,joined_on\n"
        "Ada,ada@example.org,active,2026-01-15\n"
        "Bad,not-an-email,active,\n"
        "Grace,grace@example.org,paused,2026-02-01\n"
    )
    result = import_rows(memory_store, "members", rows, actor=ACTOR)
    assert result.exit_status == 1
    assert [row.status for row in result.rows] == ["created", "error", "created"]
    assert result.rows[1].row == 3
    assert result.rows[1].code == "validation_error"
    grace = find_member_by_email(memory_store, "grace@example.org")
    assert grace is not None and grace.status == "paused"
    assert grace.joined_on == "2026-02-01"
    summary = memory_store.one("SELECT detail FROM audit_log WHERE action = 'import.completed'")
    assert summary is not None
    detail = json.loads(str(summary["detail"]))
    assert detail["created"] == 2 and detail["failed"] == 1
    created = memory_store.one(
        "SELECT detail FROM audit_log WHERE action = 'member.created' ORDER BY id LIMIT 1"
    )
    assert json.loads(str(created["detail"]))["via"] == "import"


def test_savepoint_isolation_bad_row_leaves_neighbours(memory_store: Store) -> None:
    rows = member_rows(
        "name,email\nAda,ada@example.org\nAda Again,ada@example.org\nGrace,grace@example.org\n"
    )
    result = import_rows(memory_store, "members", rows, actor=ACTOR)
    assert [row.status for row in result.rows] == ["created", "error", "created"]
    assert result.rows[1].code == "conflict"
    assert [member.email for member in list_members(memory_store)] == [
        "ada@example.org",
        "grace@example.org",
    ]
