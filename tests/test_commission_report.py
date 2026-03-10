from __future__ import annotations

from datetime import datetime, timezone

from kilnkeeper.commission_money import pay_commission
from kilnkeeper.commissions import accept_commission, create_commission
from kilnkeeper.members import create_member
from kilnkeeper.reports.commissions import commissions_report
from kilnkeeper.store import Store

ACTOR = "desk"


def test_commissions_report_pipeline_and_overdue(memory_store: Store) -> None:
    client = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR).id
    commission = create_commission(
        memory_store,
        client,
        title="Dinner set",
        total_price_cents=10_000,
        actor=ACTOR,
    )
    memory_store.execute(
        "UPDATE commissions SET due_on = '2026-01-01' WHERE id = ?", (commission.id,)
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=2_000, actor=ACTOR)
    report = commissions_report(memory_store, now=datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert report["open_count"] == 1
    assert report["overdue_count"] == 1
    assert report["balance_due_cents"] == 3_000
    rows = report["commissions"]
    assert isinstance(rows, list)
    assert rows[0]["overdue"] is True
