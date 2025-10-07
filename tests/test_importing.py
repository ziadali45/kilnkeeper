import json

from kilnkeeper.importing import import_rows
from kilnkeeper.members import create_member, find_member_by_email, list_members, set_member_status
from kilnkeeper.pieces import get_piece, piece_history
from kilnkeeper.resources import create_resource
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


def test_atomic_rolls_back_everything(memory_store: Store) -> None:
    rows = member_rows("name,email\nAda,ada@example.org\nBad,not-an-email\n")
    result = import_rows(memory_store, "members", rows, actor=ACTOR, atomic=True)
    assert result.exit_status == 1
    assert [row.status for row in result.rows] == ["skipped", "error"]
    assert list_members(memory_store) == []
    audits = memory_store.scalar("SELECT COUNT(*) FROM audit_log")
    assert audits == 1  # summary audit only; row audits rolled back


def test_dry_run_writes_nothing_and_mirrors_exit(memory_store: Store) -> None:
    rows = member_rows("name,email\nAda,ada@example.org\nBad,not-an-email\n")
    result = import_rows(memory_store, "members", rows, actor=ACTOR, dry_run=True)
    assert result.dry_run is True
    assert result.exit_status == 1
    assert [row.status for row in result.rows] == ["created", "error"]
    assert list_members(memory_store) == []
    # Only the import summary audit survives the dry-run rollback.
    assert memory_store.scalar("SELECT COUNT(*) FROM audit_log") == 1
    assert (
        memory_store.scalar("SELECT COUNT(*) FROM audit_log WHERE action = 'import.completed'") == 1
    )
    clean = import_rows(
        memory_store,
        "members",
        member_rows("name,email\nAda,ada@example.org\n"),
        actor=ACTOR,
        dry_run=True,
    )
    assert clean.exit_status == 0
    assert list_members(memory_store) == []


def test_duplicate_skip_and_update_policies(memory_store: Store) -> None:
    import_rows(
        memory_store,
        "members",
        member_rows("name,email,joined_on,notes\nAda,ada@example.org,2026-01-15,first\n"),
        actor=ACTOR,
    )
    skipped = import_rows(
        memory_store,
        "members",
        member_rows("name,email\nAda Changed,ada@example.org\n"),
        actor=ACTOR,
        on_duplicate="skip",
    )
    assert skipped.exit_status == 0
    assert skipped.rows[0].status == "skipped"
    updated = import_rows(
        memory_store,
        "members",
        member_rows(
            "name,email,phone,status,joined_on\n"
            "Ada Lovelace,ada@example.org,555,paused,2020-01-01\n"
        ),
        actor=ACTOR,
        on_duplicate="update",
    )
    assert updated.rows[0].status == "updated"
    ada = find_member_by_email(memory_store, "ada@example.org")
    assert ada is not None
    assert ada.name == "Ada Lovelace"
    assert ada.phone == "555"
    assert ada.status == "paused"
    assert ada.joined_on == "2026-01-15"  # update never moves joined_on
    assert ada.notes == "first"  # absent notes field keeps current value


def piece_rows(text: str) -> list:
    return parse_transfer(text, "pieces", "csv")


def test_piece_import_state_shelf_and_unknown_member(memory_store: Store) -> None:
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    set_member_status(memory_store, ada.id, "left", actor=ACTOR)
    shelf = create_resource(memory_store, kind="shelf", name="Shelf A", actor=ACTOR, capacity=10)
    rows = piece_rows(
        "member_email,title,clay_body,weight_grams,shelf_units,state,shelf\n"
        "ada@example.org,Mug,stoneware,420,2,ready,shelf:Shelf A\n"
        "ghost@example.org,Bowl,porcelain,300,,thrown,\n"
        "ada@example.org,Old Vase,earthenware,900,,picked_up,\n"
        "ada@example.org,Bad Shelf,stoneware,100,,thrown,wheel:Wheel 1\n"
        "ada@example.org,Heavy,stoneware,420g,,thrown,\n"
    )
    result = import_rows(memory_store, "pieces", rows, actor=ACTOR)
    assert [row.status for row in result.rows] == [
        "created",
        "error",
        "created",
        "error",
        "error",
    ]
    assert result.rows[1].code == "not_found"
    mug_id = result.rows[0].record_id
    assert mug_id is not None
    mug = get_piece(memory_store, mug_id)
    assert mug.state == "ready"
    assert mug.shelf_resource_id == shelf.id
    assert mug.shelf_units == 2
    history = piece_history(memory_store, mug_id)
    assert len(history) == 1
    assert history[0].from_state is None
    assert history[0].to_state == "ready"
    assert history[0].note == "imported"


def test_piece_reimport_duplicate_policies(memory_store: Store) -> None:
    create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    text = (
        "member_email,title,clay_body,weight_grams,state\nada@example.org,Mug,stoneware,420,ready\n"
    )
    first = import_rows(memory_store, "pieces", piece_rows(text), actor=ACTOR)
    assert first.rows[0].status == "created"
    again = import_rows(memory_store, "pieces", piece_rows(text), actor=ACTOR)
    assert again.rows[0].status == "error"
    assert again.rows[0].code == "conflict"
    skipped = import_rows(
        memory_store, "pieces", piece_rows(text), actor=ACTOR, on_duplicate="skip"
    )
    assert skipped.rows[0].status == "skipped"
    assert skipped.rows[0].record_id == first.rows[0].record_id
    allowed = import_rows(
        memory_store, "pieces", piece_rows(text), actor=ACTOR, on_duplicate="allow"
    )
    assert allowed.rows[0].status == "created"
    assert memory_store.scalar("SELECT COUNT(*) FROM pieces") == 2


def test_update_import_clears_phone_and_reports_joined_on(memory_store: Store) -> None:
    import_rows(
        memory_store,
        "members",
        member_rows("name,email,phone,joined_on\nAda,ada@example.org,555,2026-01-15\n"),
        actor=ACTOR,
    )
    updated = import_rows(
        memory_store,
        "members",
        member_rows("name,email,phone,joined_on\nAda,ada@example.org,,1999-01-01\n"),
        actor=ACTOR,
        on_duplicate="update",
    )
    ada = find_member_by_email(memory_store, "ada@example.org")
    assert ada is not None
    assert ada.phone is None
    assert ada.joined_on == "2026-01-15"
    assert updated.rows[0].ignored_fields == ("joined_on",)


def test_atomic_failure_and_dry_run_leave_audit(memory_store: Store) -> None:
    rows = member_rows("name,email\nAda,ada@example.org\nBad,not-an-email\n")
    result = import_rows(memory_store, "members", rows, actor=ACTOR, atomic=True)
    assert result.exit_status == 1
    assert list_members(memory_store) == []
    dry = import_rows(
        memory_store,
        "members",
        member_rows("name,email\nAda,ada@example.org\n"),
        actor=ACTOR,
        dry_run=True,
    )
    assert dry.rows[0].status == "created"
    assert list_members(memory_store) == []
    audits = memory_store.all(
        "SELECT detail FROM audit_log WHERE action = 'import.completed' ORDER BY id"
    )
    assert len(audits) == 2
    details = [json.loads(str(row["detail"])) for row in audits]
    assert details[0]["rolled_back"] is True and details[0]["failed"] == 1
    assert details[1]["rolled_back"] is True and details[1]["dry_run"] is True


def test_staff_import_export_roundtrip(memory_store: Store) -> None:
    from kilnkeeper.exporting import export_rows
    from kilnkeeper.members import create_member
    from kilnkeeper.staff import list_staff
    from kilnkeeper.transfer import TransferRow

    create_member(memory_store, name="Tess", email="tess@example.org", actor=ACTOR)
    rows = [
        TransferRow(
            1,
            {
                "name": "Tess",
                "role": "technician",
                "hourly_rate_cents": 2000,
                "status": "active",
                "member_email": "tess@example.org",
            },
        ),
        TransferRow(
            2,
            {"name": "Bad", "role": "boss", "hourly_rate_cents": 100},
        ),
    ]
    result = import_rows(memory_store, "staff", rows, actor=ACTOR)
    assert [row.status for row in result.rows] == ["created", "error"]
    exported = export_rows(memory_store, "staff")
    assert exported[0]["member_email"] == "tess@example.org"
    assert exported[0]["hourly_rate_cents"] == 2000
    again = import_rows(memory_store, "staff", rows[:1], actor=ACTOR, on_duplicate="skip")
    assert again.rows[0].status == "skipped"
    updated = import_rows(
        memory_store,
        "staff",
        [TransferRow(1, {"name": "Tess", "role": "technician", "hourly_rate_cents": 2200})],
        actor=ACTOR,
        on_duplicate="update",
    )
    assert updated.rows[0].status == "updated"
    assert list_staff(memory_store)[0].hourly_rate_cents == 2200


def test_staff_import_update_relinks_member_and_matches_case(memory_store: Store) -> None:
    from kilnkeeper.members import create_member
    from kilnkeeper.staff import add_staff, list_staff
    from kilnkeeper.transfer import TransferRow

    member = create_member(memory_store, name="Tess", email="tess2@example.org", actor=ACTOR)
    add_staff(memory_store, name="Tess", role="technician", hourly_rate_cents=2000, actor=ACTOR)
    result = import_rows(
        memory_store,
        "staff",
        [
            TransferRow(
                1,
                {
                    "name": " tess ",
                    "role": "technician",
                    "hourly_rate_cents": 2000,
                    "member_email": "tess2@example.org",
                },
            )
        ],
        actor=ACTOR,
        on_duplicate="update",
    )
    assert result.rows[0].status == "updated"
    people = list_staff(memory_store)
    assert len(people) == 1
    assert people[0].member_id == member.id
