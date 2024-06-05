import json

import pytest

from kilnkeeper.errors import UnknownFieldError, ValidationError
from kilnkeeper.transfer import (
    ImportResult,
    RowResult,
    TransferRow,
    clean_row_fields,
    field_present,
    parse_csv_transfer,
    parse_date_field,
    parse_int_field,
    parse_json_transfer,
    parse_str_field,
    parse_transfer,
)


def envelope(**overrides: object) -> str:
    document: dict[str, object] = {
        "format": "kilnkeeper.members",
        "version": 1,
        "exported_at": "2027-03-02T09:00:00Z",
        "members": [{"name": "Ada", "email": "ada@example.org"}],
    }
    document.update(overrides)
    return json.dumps(document)


def test_valid_envelope_rows_are_numbered() -> None:
    rows = parse_json_transfer(envelope(), "members")
    assert [(row.number, row.fields["email"]) for row in rows] == [(1, "ada@example.org")]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        envelope(format="kilnkeeper.pieces"),
        envelope(version=2),
        envelope(version="1"),
        envelope(extra=1),
        envelope(members={}),
        envelope(members=["Ada"]),
    ],
)
def test_envelope_rejection_matrix(text: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_json_transfer(text, "members")
    assert caught.value.exit_status == 2


def test_csv_bom_quoting_and_physical_line_numbers() -> None:
    text = (
        "\ufeffname,email,notes\n"
        '"Ada, A.",ada@example.org,"line one\nline two"\n'
        "Grace,grace@example.org,\n"
    )
    rows = parse_csv_transfer(text, "members")
    assert [row.number for row in rows] == [2, 4]
    assert rows[0].fields["name"] == "Ada, A."
    assert rows[0].fields["notes"] == "line one\nline two"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "name,emial\nAda,ada@example.org\n",
        "name,name,email\nAda,Ada,ada@example.org\n",
        "name\nAda\n",
        "name,email\nAda\n",
        "name,email\nAda,ada@example.org,extra\n",
    ],
)
def test_csv_header_and_width_rejection(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_csv_transfer(text, "members")


def test_exported_only_fields_ignored_unknown_refused() -> None:
    row = TransferRow(
        number=3,
        fields={"id": 9, "created_at": "x", "name": "Ada", "email": "ada@example.org"},
    )
    assert clean_row_fields("members", row) == {"name": "Ada", "email": "ada@example.org"}
    typo = TransferRow(number=4, fields={"name": "Ada", "emial": "ada@example.org"})
    with pytest.raises(UnknownFieldError) as caught:
        clean_row_fields("members", typo)
    assert caught.value.code == "unknown_field"
    assert caught.value.details["row"] == 4


def test_strict_type_rejection() -> None:
    assert parse_int_field({"weight_grams": "420"}, "weight_grams") == 420
    assert parse_int_field({"weight_grams": 420}, "weight_grams") == 420
    for bad in ("420g", 4.5, True, None, ""):
        with pytest.raises(ValidationError):
            parse_int_field({"weight_grams": bad}, "weight_grams")
    assert parse_date_field({"joined_on": "2027-03-02"}, "joined_on").isoformat() == "2027-03-02"
    for bad_date in ("2027-02-30", "03/02/2027", 20270302):
        with pytest.raises(ValidationError):
            parse_date_field({"joined_on": bad_date}, "joined_on")
    assert parse_str_field({"phone": ""}, "phone") is None
    assert not field_present({"phone": "  "}, "phone")
    with pytest.raises(ValidationError):
        parse_str_field({"name": 7}, "name", required=True)


def test_row_limit_is_file_level() -> None:
    rows = [{"name": "Ada", "email": "ada@example.org"}] * 10_001
    with pytest.raises(ValidationError, match="limit is 10000"):
        parse_transfer(envelope(members=rows), "members", "json")


def test_row_numbering_json_vs_csv() -> None:
    document = {
        "format": "kilnkeeper.members",
        "version": 1,
        "members": [{"name": "Ada", "email": "ada@example.org"}],
    }
    assert parse_json_transfer(json.dumps(document), "members")[0].number == 1
    csv_rows = parse_csv_transfer(
        "name,email\nAda,ada@example.org\n\nGrace,grace@example.org\n", "members"
    )
    assert [row.number for row in csv_rows] == [2, 4]


def test_import_result_counts_and_exit_status() -> None:
    result = ImportResult(
        kind="members",
        rows=(
            RowResult(row=2, status="created", record_id=7, ignored_fields=("id",)),
            RowResult(row=3, status="skipped", record_id=8),
            RowResult(row=4, status="error", code="conflict", message="duplicate"),
        ),
    )
    payload = result.to_dict()
    assert payload["created"] == 1
    assert payload["skipped"] == 1
    assert payload["failed"] == 1
    assert payload["_exit_status"] == 1
    assert payload["rows"][0]["ignored_fields"] == ["id"]  # type: ignore[index]
    clean = ImportResult(kind="pieces", rows=(RowResult(row=1, status="created", record_id=1),))
    assert clean.exit_status == 0
