from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import NotFoundError
from kilnkeeper.gift_cards import (
    GiftCard,
    code_hash,
    effective_status,
    generate_code,
    normalise_code,
)

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _card(status: str = "active", expires_at: str | None = None) -> GiftCard:
    return GiftCard(
        id=1,
        code_last4="ABCD",
        status=status,
        face_cents=5000,
        purchaser_member_id=None,
        recipient_member_id=None,
        recipient_name="",
        issue_method="cash",
        issue_reference="",
        issue_charge_id=None,
        issued_by="desk",
        issued_at="2027-01-01T00:00:00Z",
        expires_at=expires_at,
        replaced_by_card_id=None,
        note="",
    )


def test_code_format_check_char_and_hash() -> None:
    code = generate_code()
    assert re.fullmatch(r"[2-9A-Z]{4}(-[2-9A-Z]{4}){3}", code)
    assert normalise_code(code.lower().replace("-", " ")) == code.replace("-", "")
    assert len(code_hash(code)) == 64
    assert code.replace("-", "") not in code_hash(code)
    broken = code[:-1] + ("2" if code[-1] != "2" else "3")
    with pytest.raises(NotFoundError):
        normalise_code(broken)
    with pytest.raises(NotFoundError):
        normalise_code("not-a-code")


def test_effective_status_is_derived() -> None:
    assert effective_status(_card(), 100, now=NOW) == "active"
    assert effective_status(_card(), 0, now=NOW) == "depleted"
    expired = (NOW - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    assert effective_status(_card(expires_at=expired), 100, now=NOW) == "expired"
    assert effective_status(_card(status="frozen"), 0, now=NOW) == "frozen"
