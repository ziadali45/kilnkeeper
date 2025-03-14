from __future__ import annotations

from datetime import timedelta

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.pieces import get_piece
from kilnkeeper.shop_listings import get_listing
from kilnkeeper.shop_products import get_product, product_stock
from kilnkeeper.shop_returns import list_payouts, pay_payout, return_item, void_sale
from kilnkeeper.shop_sales import create_sale, get_sale
from kilnkeeper.store import Store
from kilnkeeper.timewin import now_utc
from test_shop_sales import ACTOR, seed


def test_void_same_day_reverses_everything(memory_store: Store) -> None:
    _member, tool_id, listing_id = seed(memory_store)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 2)],
        listing_ids=[listing_id],
        payment_method="card",
    )
    voided = void_sale(memory_store, sale.id, actor=ACTOR, reason="wrong items")
    assert voided.status == "voided"
    assert product_stock(memory_store, get_product(memory_store, tool_id)) == 10
    listing = get_listing(memory_store, listing_id)
    assert listing.status == "listed"
    assert get_piece(memory_store, listing.piece_id).state == "ready"
    assert list_payouts(memory_store, status="reversed")
    with pytest.raises(ConflictError):
        void_sale(memory_store, sale.id, actor=ACTOR, reason="again")
    # Receipt number is never reused.
    next_sale = create_sale(
        memory_store, actor=ACTOR, product_items=[(tool_id, 1)], payment_method="cash"
    )
    assert next_sale.receipt_number == 2


def test_void_next_day_refused(memory_store: Store) -> None:
    _member, tool_id, _listing = seed(memory_store)
    yesterday = now_utc() - timedelta(days=1)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        payment_method="cash",
        now=yesterday,
    )
    with pytest.raises(ConflictError):
        void_sale(memory_store, sale.id, actor=ACTOR, reason="too late")


def test_partial_returns_refund_exact_total(memory_store: Store) -> None:
    _member, tool_id, _listing = seed(memory_store)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 3)],
        payment_method="card",
        discount_percent=10,
        discount_reason="sale",
        tax_percent=7,
    )
    item = sale.items[0]
    refunds = []
    for _ in range(3):
        result = return_item(memory_store, sale.id, item.id, 1, actor=ACTOR, refund_method="card")
        refunds.append(int(result["refund_cents"]))  # type: ignore[arg-type]
    assert sum(refunds) == sale.total_cents
    assert get_sale(memory_store, sale.id).status == "returned"
    assert product_stock(memory_store, get_product(memory_store, tool_id)) == 10
    with pytest.raises(ConflictError):
        return_item(memory_store, sale.id, item.id, 1, actor=ACTOR, refund_method="card")


def test_on_account_return_adjusts_balance(memory_store: Store) -> None:
    member_id, tool_id, _listing = seed(memory_store)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 2)],
        member_id=member_id,
        on_account=True,
    )
    assert member_balance_cents(memory_store, member_id) == 1700
    return_item(memory_store, sale.id, sale.items[0].id, 1, actor=ACTOR)
    assert member_balance_cents(memory_store, member_id) == 850
    assert get_sale(memory_store, sale.id).status == "partially_returned"
    with pytest.raises(ValidationError):
        return_item(memory_store, sale.id, 9999, 1, actor=ACTOR)


def test_paid_now_return_needs_method(memory_store: Store) -> None:
    _member, tool_id, _listing = seed(memory_store)
    sale = create_sale(
        memory_store, actor=ACTOR, product_items=[(tool_id, 1)], payment_method="cash"
    )
    with pytest.raises(ValidationError):
        return_item(memory_store, sale.id, sale.items[0].id, 1, actor=ACTOR)


def test_payout_paid_once_and_survives_return(memory_store: Store) -> None:
    member_id, _tool, listing_id = seed(memory_store)
    sale = create_sale(memory_store, actor=ACTOR, listing_ids=[listing_id], payment_method="cash")
    payout = list_payouts(memory_store, member_id=member_id, status="owed")[0]
    paid = pay_payout(memory_store, payout.id, actor=ACTOR, method="transfer")
    assert paid.status == "paid"
    with pytest.raises(ConflictError):
        pay_payout(memory_store, payout.id, actor=ACTOR, method="transfer")
    # Returning after payout: money already moved stays moved, and
    # the piece is not auto-relisted — a resale would pay the maker
    # a second time for one net sale.
    return_item(memory_store, sale.id, sale.items[0].id, 1, actor=ACTOR, refund_method="cash")
    assert list_payouts(memory_store, status="paid")
    assert get_listing(memory_store, listing_id).status == "withdrawn"
    assert get_piece(memory_store, get_listing(memory_store, listing_id).piece_id).state == "ready"
    with pytest.raises(ConflictError):
        create_sale(memory_store, actor=ACTOR, listing_ids=[listing_id], payment_method="cash")
    assert not list_payouts(memory_store, status="owed")


def test_gift_tender_return_and_void_restore_card(memory_store: Store) -> None:
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card

    member_id, tool_id, _listing = seed(memory_store)
    issued = issue_gift_card(memory_store, amount_cents=1000, actor=ACTOR)
    assert issued.code is not None
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 2)],
        member_id=member_id,
        on_account=True,
        gift_cards=[(issued.code, None)],
    )
    result = return_item(memory_store, sale.id, sale.items[0].id, 2, actor=ACTOR)
    assert result["refund_cents"] == 1700
    assert card_balance(memory_store, issued.card.id) == 1000
    assert member_balance_cents(memory_store, member_id) == 0

    second = issue_gift_card(memory_store, amount_cents=2000, actor=ACTOR)
    assert second.code is not None
    sale2 = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        gift_cards=[(second.code, None)],
    )
    void_sale(memory_store, sale2.id, actor=ACTOR, reason="wrong item")
    assert card_balance(memory_store, second.card.id) == 2000
