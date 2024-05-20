import json

import pytest

from kilnkeeper.errors import ValidationError
from kilnkeeper.transfer import parse_json_transfer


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
