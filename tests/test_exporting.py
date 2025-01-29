import json
import os
import stat
from pathlib import Path

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.exporting import export_records, export_rows, render_export
from kilnkeeper.importing import import_rows
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.pieces import create_piece
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.transfer import parse_transfer

ACTOR = "desk"


def seed(store: Store) -> None:
    grace = create_member(
        store, name="=Grace", email="grace@example.org", actor=ACTOR, notes="+formula"
    )
    ada = create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    set_member_status(store, grace.id, "paused", actor=ACTOR)
    shelf = create_resource(store, kind="shelf", name="Shelf A", actor=ACTOR, capacity=10)
    create_piece(
        store,
        member_id=ada.id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=420,
        actor=ACTOR,
        shelf_resource_id=shelf.id,
        initial_state="ready",
        event_note="imported",
    )


def test_export_order_shape_and_formula_escaping(memory_store: Store) -> None:
    seed(memory_store)
    rows = export_rows(memory_store, "members")
    assert [row["email"] for row in rows] == ["ada@example.org", "grace@example.org"]
    csv_text = render_export("members", rows, "csv")
    assert "'=Grace" in csv_text
    assert "'+formula" in csv_text
    parsed = parse_transfer(csv_text, "members", "csv")
    assert parsed[1].fields["name"] == "=Grace"
    assert parsed[1].fields["notes"] == "+formula"
    document = json.loads(render_export("pieces", export_rows(memory_store, "pieces"), "json"))
    assert document["format"] == "kilnkeeper.pieces"
    assert document["pieces"][0]["shelf"] == "shelf:Shelf A"
    assert document["pieces"][0]["member_email"] == "ada@example.org"


def test_export_file_permissions_overwrite_and_audit(memory_store: Store, tmp_path: Path) -> None:
    seed(memory_store)
    destination = tmp_path / "members.csv"
    payload = export_records(memory_store, "members", destination=str(destination), actor=ACTOR)
    assert payload["format"] == "csv"
    assert payload["rows"] == 2
    if os.name == "posix":
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    with pytest.raises(ConflictError):
        export_records(memory_store, "members", destination=str(destination), actor=ACTOR)
    export_records(memory_store, "members", destination=str(destination), actor=ACTOR, force=True)
    audit = memory_store.one(
        "SELECT detail FROM audit_log WHERE action = 'export.completed' ORDER BY id DESC LIMIT 1"
    )
    detail = json.loads(str(audit["detail"]))
    assert detail["destination"] == "members.csv"
    with pytest.raises(ValidationError):
        export_records(memory_store, "members", destination=str(tmp_path / "x.txt"), actor=ACTOR)
    stdout_payload = export_records(
        memory_store, "members", destination="-", actor=ACTOR, file_format="json"
    )
    assert str(stdout_payload["_stdout"]).startswith("{")


def _comparable(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return [
        {key: value for key, value in row.items() if key not in ("id", "created_at", "updated_at")}
        for row in rows
    ]


def test_full_round_trip_a_to_b(memory_store: Store) -> None:
    seed(memory_store)
    other = Store.open(":memory:", create=True)
    try:
        create_resource(other, kind="shelf", name="Shelf A", actor=ACTOR, capacity=10)
        for kind in ("members", "pieces"):
            text = render_export(kind, export_rows(memory_store, kind), "csv")
            result = import_rows(other, kind, parse_transfer(text, kind, "csv"), actor=ACTOR)
            assert result.exit_status == 0, result.to_dict()
            assert _comparable(export_rows(other, kind)) == _comparable(
                export_rows(memory_store, kind)
            )
    finally:
        other.close()


def test_export_onto_database_path_refused(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    before = (tmp_path / "studio.db").read_bytes()
    with pytest.raises(ValidationError):
        export_records(
            store,
            "members",
            destination=str(tmp_path / "studio.db"),
            actor=ACTOR,
            file_format="csv",
            force=True,
        )
    assert (tmp_path / "studio.db").read_bytes() == before


def test_csv_escape_round_trip_quote_leader_names(memory_store: Store) -> None:
    create_member(memory_store, name="'=Eve", email="eve@example.org", actor=ACTOR, notes="''+odd")
    csv_text = render_export("members", export_rows(memory_store, "members"), "csv")
    parsed = parse_transfer(csv_text, "members", "csv")
    assert parsed[0].fields["name"] == "'=Eve"
    assert parsed[0].fields["notes"] == "''+odd"


def test_export_refuses_more_rows_than_import_accepts() -> None:
    rows = [{"name": f"Member {index}"} for index in range(10_001)]
    with pytest.raises(ValidationError):
        render_export("members", rows, "csv")
