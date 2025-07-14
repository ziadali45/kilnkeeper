from __future__ import annotations

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.errors import ConflictError, InsufficientStockError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, get_piece
from kilnkeeper.shop_listings import get_listing, list_piece
from kilnkeeper.shop_products import create_product, get_product, product_stock, receive_stock
from kilnkeeper.shop_sales import create_sale, get_sale_by_receipt, list_sales
from kilnkeeper.store import Store

ACTOR = "desk"


def seed(memory_store: Store) -> tuple[int, int, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    tool = create_product(memory_store, sku="TOOL-1", name="Rib tool", actor=ACTOR, price_cents=850)
    receive_stock(memory_store, tool.id, 10, actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=member.id,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor=ACTOR,
        initial_state="ready",
    )
    listing = list_piece(
        memory_store, piece.id, price_cents=4500, commission_percent=30, actor=ACTOR
    )
    return member.id, tool.id, listing.id


def test_paid_sale_draws_stock_and_sells_piece(memory_store: Store) -> None:
    _member, tool_id, listing_id = seed(memory_store)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 2)],
        listing_ids=[listing_id],
        payment_method="card",
    )
    assert sale.receipt_number == 1
    assert sale.gross_cents == 2 * 850 + 4500
    assert sale.total_cents == sale.gross_cents
    assert sale.charge_id is None
    assert product_stock(memory_store, get_product(memory_store, tool_id)) == 8
    assert get_listing(memory_store, listing_id).status == "sold"
    piece_id = get_listing(memory_store, listing_id).piece_id
    assert get_piece(memory_store, piece_id).state == "sold"
    payout = memory_store.one("SELECT * FROM maker_payouts")
    assert payout is not None
    # Commission on the full price when there is no discount.
    assert int(payout["commission_cents"]) == 1350
    assert int(payout["owed_cents"]) == 3150
    assert get_sale_by_receipt(memory_store, 1).id == sale.id


def test_discount_shared_before_commission_and_tax_after(memory_store: Store) -> None:
    _member, _tool, listing_id = seed(memory_store)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        listing_ids=[listing_id],
        payment_method="cash",
        discount_percent=10,
        discount_reason="seconds sale",
        tax_percent=10,
    )
    assert sale.discount_cents == 450
    assert sale.tax_cents == 405
    assert sale.total_cents == 4455
    payout = memory_store.one("SELECT * FROM maker_payouts")
    assert payout is not None
    # Maker shares the discount: payout on 4050, commission 30%.
    assert int(payout["gross_cents"]) == 4050
    assert int(payout["owed_cents"]) == 2835


def test_on_account_sale_charges_member(memory_store: Store) -> None:
    member_id, tool_id, _listing = seed(memory_store)
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        member_id=member_id,
        on_account=True,
    )
    assert sale.charge_id is not None
    assert member_balance_cents(memory_store, member_id) == 850
    with pytest.raises(ValidationError):
        create_sale(memory_store, actor=ACTOR, product_items=[(tool_id, 1)], on_account=True)
    with pytest.raises(ValidationError):
        create_sale(
            memory_store,
            actor=ACTOR,
            product_items=[(tool_id, 1)],
            member_id=member_id,
            on_account=True,
            payment_method="cash",
        )


def test_failed_sale_leaves_nothing(memory_store: Store) -> None:
    _member, tool_id, listing_id = seed(memory_store)
    with pytest.raises(InsufficientStockError):
        create_sale(
            memory_store,
            actor=ACTOR,
            product_items=[(tool_id, 99)],
            listing_ids=[listing_id],
            payment_method="card",
        )
    assert list_sales(memory_store) == []
    assert product_stock(memory_store, get_product(memory_store, tool_id)) == 10
    assert get_listing(memory_store, listing_id).status == "listed"
    # Receipt numbers are not burned by the failed sale.
    sale = create_sale(
        memory_store, actor=ACTOR, product_items=[(tool_id, 1)], payment_method="cash"
    )
    assert sale.receipt_number == 1


def test_sale_validation(memory_store: Store) -> None:
    _member, tool_id, listing_id = seed(memory_store)
    with pytest.raises(ValidationError):
        create_sale(memory_store, actor=ACTOR, payment_method="cash")
    with pytest.raises(ValidationError):
        create_sale(
            memory_store,
            actor=ACTOR,
            listing_ids=[listing_id, listing_id],
            payment_method="cash",
        )
    with pytest.raises(ValidationError):
        create_sale(memory_store, actor=ACTOR, product_items=[(tool_id, 1)])
    with pytest.raises(ValidationError):
        create_sale(
            memory_store,
            actor=ACTOR,
            product_items=[(tool_id, 1)],
            payment_method="cash",
            discount_percent=10,
        )
    # 100% discount needs no settlement at all.
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        discount_percent=100,
        discount_reason="gift",
    )
    assert sale.total_cents == 0
    with pytest.raises(ConflictError):
        _sell_twice(memory_store, listing_id)


def _sell_twice(memory_store: Store, listing_id: int) -> None:
    create_sale(memory_store, actor=ACTOR, listing_ids=[listing_id], payment_method="cash")
    create_sale(memory_store, actor=ACTOR, listing_ids=[listing_id], payment_method="cash")


def test_sale_request_id_replays(memory_store: Store) -> None:
    _member, tool_id, _listing = seed(memory_store)
    first = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 2)],
        payment_method="cash",
        request_id="sale-1",
    )
    again = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 2)],
        payment_method="cash",
        request_id="sale-1",
    )
    assert again.id == first.id
    assert product_stock(memory_store, get_product(memory_store, tool_id)) == 8
    with pytest.raises(ConflictError):
        create_sale(
            memory_store,
            actor=ACTOR,
            product_items=[(tool_id, 3)],
            payment_method="cash",
            request_id="sale-1",
        )


def test_sale_promo_before_manual_and_tax(memory_store: Store) -> None:
    from kilnkeeper.promos import create_rule

    _member, tool_id, _listing = seed(memory_store)
    create_rule(memory_store, name="Spring", actor=ACTOR, code="SPRING10", percent=10, scope="shop")
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 10)],
        payment_method="cash",
        promo_codes=["spring10"],
        discount_percent=10,
        discount_reason="staff",
        tax_percent=10,
    )
    # Gross 8500, promo 850, manual 765, tax 689 (10% of 6885, half-up).
    assert sale.promo_discount_cents == 850
    assert sale.discount_cents == 765
    assert sale.tax_cents == 689
    assert sale.total_cents == 7574
    with pytest.raises(ValidationError):
        create_sale(
            memory_store,
            actor=ACTOR,
            product_items=[(tool_id, 1)],
            payment_method="cash",
            promo_codes=["NOPE"],
        )


def test_consignment_studio_borne_promo_keeps_payout(memory_store: Store) -> None:
    from kilnkeeper.promos import create_rule

    _member, _tool, listing_id = seed(memory_store)
    create_rule(
        memory_store,
        name="Gallery",
        actor=ACTOR,
        code="GALLERY10",
        percent=10,
        scope="shop",
        includes_consignment=True,
        discount_bearer="studio",
    )
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        listing_ids=[listing_id],
        payment_method="cash",
        promo_codes=["GALLERY10"],
    )
    assert sale.total_cents == 4050
    payout = memory_store.one("SELECT * FROM maker_payouts")
    assert payout is not None
    assert int(payout["gross_cents"]) == 4500
    assert int(payout["owed_cents"]) == 3150


def test_sale_gift_tender_split(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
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
    assert sale.total_cents == 1700
    assert sale.gift_tender_cents == 1000
    assert card_balance(memory_store, issued.card.id) == 0
    assert member_balance_cents(memory_store, member_id) == 700
    tenders = memory_store.all("SELECT kind, amount_cents FROM shop_sale_tenders ORDER BY id")
    assert [(row["kind"], int(row["amount_cents"])) for row in tenders] == [
        ("gift_card", 1000),
        ("on_account", 700),
    ]
    full = issue_gift_card(memory_store, amount_cents=5000, actor=ACTOR)
    assert full.code is not None
    covered = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        gift_cards=[(full.code, 850)],
    )
    assert covered.gift_tender_cents == 850
    assert card_balance(memory_store, full.card.id) == 4150


def test_sale_replay_rejects_different_promo_terms(memory_store: Store) -> None:
    from kilnkeeper.promos import create_rule

    _member, tool_id, _listing_id = seed(memory_store)
    create_rule(memory_store, name="Ten", actor=ACTOR, code="TEN", percent=10, scope="shop")
    sale = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        payment_method="cash",
        promo_codes=["TEN"],
        request_id="sale-1",
    )
    replay = create_sale(
        memory_store,
        actor=ACTOR,
        product_items=[(tool_id, 1)],
        payment_method="cash",
        promo_codes=["TEN"],
        request_id="sale-1",
    )
    assert replay.id == sale.id
    with pytest.raises(ConflictError, match="different sale"):
        create_sale(
            memory_store,
            actor=ACTOR,
            product_items=[(tool_id, 1)],
            payment_method="cash",
            request_id="sale-1",
        )
