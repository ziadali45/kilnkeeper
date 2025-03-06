from __future__ import annotations

from kilnkeeper.gift_issue import issue_gift_card
from kilnkeeper.reports.gift_promo import gift_cards_report, promo_report
from kilnkeeper.store import Store

ACTOR = "front-desk"


def test_gift_and_promo_reports(memory_store: Store) -> None:
    issue_gift_card(memory_store, amount_cents=5000, actor=ACTOR)
    report = gift_cards_report(memory_store)
    assert report["outstanding_liability_cents"] == 5000
    assert report["cards_by_status"] == {"active": 1}
    assert promo_report(memory_store) == {"rules": [], "released_applications": 0}
