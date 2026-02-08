import hashlib
import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main
from kilnkeeper.store import Store


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert main(["--db", path, "init"]) == 0
    return path


def test_doctor_healthy_exit_0(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["--db", db, "--json", "doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok"
    names = {check["name"] for check in report["checks"]}
    assert {"integrity", "schema_version", "stranded_pieces"} <= names


def test_doctor_missing_db_exit_2(tmp_path: Path) -> None:
    assert main(["--db", str(tmp_path / "nope.db"), "doctor"]) == 2


def test_doctor_stranded_piece_exit_1(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    store = Store.open(db)
    store.execute(
        "INSERT INTO members (name, email, status, joined_on, created_at, updated_at)"
        " VALUES ('Ada', 'ada@example.org', 'active', '2026-01-01',"
        " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    store.execute(
        "INSERT INTO pieces (member_id, title, clay_body, weight_grams, shelf_units,"
        " state, created_at, updated_at) VALUES (1, 'Mug', 'stoneware', 400, 1,"
        " 'bisque_queued', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    store.close()
    capsys.readouterr()
    assert main(["--db", db, "--json", "doctor"]) == 1
    report = json.loads(capsys.readouterr().out)
    stranded = next(c for c in report["checks"] if c["name"] == "stranded_pieces")
    assert stranded["status"] == "fail"
    assert "1" in stranded["detail"]


def test_doctor_writes_nothing(db: str) -> None:
    before = hashlib.sha256(Path(db).read_bytes()).hexdigest()
    assert main(["--db", db, "doctor"]) == 0
    after = hashlib.sha256(Path(db).read_bytes()).hexdigest()
    assert before == after


def test_doctor_warns_overdue_commission(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    store = Store.open(db)
    store.execute(
        "INSERT INTO members (name, email, status, joined_on, created_at, updated_at)"
        " VALUES ('Ada', 'ada@example.org', 'active', '2026-01-01',"
        " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    store.execute(
        "INSERT INTO commissions (client_member_id, title, quantity, status,"
        " total_price_cents, deposit_percent, deposit_due_cents,"
        " nonrefundable_deposit_percent, cancellation_fee_percent, due_on,"
        " created_by, created_at, updated_at) VALUES"
        " (1, 'Set', 1, 'in_progress', 10000, 50, 5000, 0, 0, '2020-01-01',"
        " 'desk', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    store.close()
    capsys.readouterr()
    assert main(["--db", db, "--json", "doctor"]) == 1
    report = json.loads(capsys.readouterr().out)
    check = next(c for c in report["checks"] if c["name"] == "overdue_commissions")
    assert check["status"] == "warn"


def test_doctor_warns_credit_and_stale_ready(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    store = Store.open(db)
    store.execute(
        "INSERT INTO members (name, email, status, joined_on, created_at, updated_at)"
        " VALUES ('Ada', 'ada@example.org', 'active', '2026-01-01',"
        " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    store.execute(
        "INSERT INTO payments (member_id, amount_cents, method, received_by, created_at)"
        " VALUES (1, 500, 'cash', 'desk', '2026-01-01T00:00:00Z')"
    )
    store.execute(
        "INSERT INTO pieces (member_id, title, clay_body, weight_grams, shelf_units,"
        " state, created_at, updated_at) VALUES (1, 'Mug', 'stoneware', 400, 1,"
        " 'ready', '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z')"
    )
    store.close()
    capsys.readouterr()
    assert main(["--db", db, "--json", "doctor"]) == 1
    report = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["balance_sanity"]["status"] == "warn"
    assert "in credit" in by_name["balance_sanity"]["detail"]
    assert by_name["stranded_pieces"]["status"] == "warn"


def test_doctor_warns_dead_gift_value(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_lifecycle import void_card

    store = Store.open(db)
    issued = issue_gift_card(store, amount_cents=1000, actor="desk")
    void_card(store, issued.card.id, actor="desk", reason="fraud")
    # Simulate a legacy trapped reversal straight in the ledger.
    store.execute(
        "INSERT INTO gift_card_events (gift_card_id, kind, amount_cents, created_by, created_at)"
        " VALUES (?, 'reversal', 500, 'desk', '2026-01-01T00:00:00Z')",
        (issued.card.id,),
    )
    store.close()
    capsys.readouterr()
    assert main(["--db", db, "--json", "doctor"]) == 1
    report = json.loads(capsys.readouterr().out)
    check = next(c for c in report["checks"] if c["name"] == "dead_gift_value")
    assert check["status"] == "warn"


def test_doctor_warns_stale_exhibition_and_kiln_duty(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from datetime import UTC, datetime, timedelta

    from kilnkeeper.exhibitions import create_exhibition, open_exhibition
    from kilnkeeper.programs import create_program
    from kilnkeeper.resources import create_resource
    from kilnkeeper.timewin import Window, format_instant

    store = Store.open(db)
    room = create_resource(store, kind="room", name="Gallery", actor="desk")
    past = datetime(2020, 1, 1, tzinfo=UTC)
    show = create_exhibition(
        store,
        name="Old",
        room_resource_id=room.id,
        window=Window(past, past + timedelta(days=2)),
        actor="desk",
    )
    open_exhibition(store, show.id, actor="desk")
    kiln = create_resource(
        store, kind="kiln", name="Kiln 1", actor="desk", capacity=10, max_temp_c=1300
    )
    program = create_program(
        store,
        name="Bisque",
        kind="bisque",
        actor="desk",
        target_temp_c=1000,
        ramp_c_per_hour=100,
    )
    soon = datetime.now(UTC) + timedelta(days=1)
    store.execute(
        "INSERT INTO kiln_loads (kiln_resource_id, program_id, starts_at, ends_at,"
        " state, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, 'planned', ?, ?, ?)",
        (
            kiln.id,
            program.id,
            format_instant(soon),
            format_instant(soon + timedelta(hours=10)),
            "desk",
            format_instant(soon),
            format_instant(soon),
        ),
    )
    store.close()
    capsys.readouterr()
    assert main(["--db", db, "--json", "doctor"]) == 1
    report = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["stale_exhibitions"]["status"] == "warn"
    assert by_name["kiln_duty_coverage"]["status"] == "warn"


def test_healthcheck_alias(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db, "--json", "healthcheck"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
