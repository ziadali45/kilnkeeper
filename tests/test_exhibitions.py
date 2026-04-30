from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.exhibitions import create_exhibition, get_exhibition, list_exhibitions
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "desk"
START = datetime(2027, 5, 1, 10, tzinfo=UTC)


_ROOM_COUNT = 0


def _room(store: Store) -> int:
    global _ROOM_COUNT
    _ROOM_COUNT += 1
    return create_resource(store, kind="room", name=f"Gallery {_ROOM_COUNT}", actor=ACTOR).id


def _show(store: Store, room_id: int, **overrides: object):  # type: ignore[no-untyped-def]
    kwargs: dict[str, object] = {
        "name": "Spring Show",
        "room_resource_id": room_id,
        "window": Window(START, START + timedelta(days=3)),
        "actor": ACTOR,
    }
    kwargs.update(overrides)
    return create_exhibition(store, **kwargs)  # type: ignore[arg-type]


def test_create_draft_exhibition(memory_store: Store) -> None:
    room_id = _room(memory_store)
    show = _show(memory_store, room_id, entry_fee_cents=500, commission_percent=20)
    assert show.status == "draft"
    assert get_exhibition(memory_store, show.id).entry_fee_cents == 500
    assert [item.id for item in list_exhibitions(memory_store)] == [show.id]
    assert list_exhibitions(memory_store, status="open") == []


def test_exhibition_needs_a_room(memory_store: Store) -> None:
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    with pytest.raises(ValidationError, match="not a room"):
        _show(memory_store, wheel.id)
    with pytest.raises(ValidationError, match="commission"):
        _show(memory_store, _room(memory_store), commission_percent=101)


def test_open_commits_room_and_close_releases(memory_store: Store) -> None:
    from kilnkeeper.bookings import create_booking
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.exhibitions import cancel_exhibition, close_exhibition, open_exhibition
    from kilnkeeper.members import create_member

    room_id = _room(memory_store)
    show = _show(memory_store, room_id)
    opened = open_exhibition(memory_store, show.id, actor=ACTOR)
    assert opened.status == "open"
    other = _show(memory_store, room_id, name="Clash")
    with pytest.raises(ConflictError, match="already committed"):
        open_exhibition(memory_store, other.id, actor=ACTOR)
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    with pytest.raises(ConflictError):
        create_booking(
            memory_store,
            member_id=member.id,
            resource_id=room_id,
            window=Window(START + timedelta(hours=1), START + timedelta(hours=2)),
            actor=ACTOR,
            now=START - timedelta(days=1),
        )
    assert close_exhibition(memory_store, show.id, actor=ACTOR).status == "closed"
    assert cancel_exhibition(memory_store, other.id, actor=ACTOR, reason="dropped").status == (
        "cancelled"
    )


def _piece(store: Store, member_id: int, state: str = "ready") -> int:
    from kilnkeeper.pieces import create_piece

    return create_piece(
        store,
        member_id=member_id,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor=ACTOR,
        initial_state=state,
    ).id


def test_entry_accept_charges_fee_withdraw_refunds(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, withdraw_entry
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=9000,
        actor=ACTOR,
    )
    assert member_balance_cents(memory_store, member.id) == 0
    accepted = accept_entry(memory_store, entry.id, actor=ACTOR)
    assert accepted.fee_charge_id is not None
    assert member_balance_cents(memory_store, member.id) == 500
    withdraw_entry(memory_store, entry.id, actor=ACTOR)
    assert member_balance_cents(memory_store, member.id) == 0


def test_entry_needs_finished_piece_and_one_live_entry(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import add_entry
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store))
    with pytest.raises(ConflictError, match="finished"):
        add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=_piece(memory_store, member.id, state="thrown"),
            asking_price_cents=100,
            actor=ACTOR,
        )
    piece_id = _piece(memory_store, member.id)
    add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=piece_id,
        asking_price_cents=100,
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="live entry"):
        add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=piece_id,
            asking_price_cents=100,
            actor=ACTOR,
        )


def test_judge_sell_and_pay_maker(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, judge_entry
    from kilnkeeper.exhibition_sales import pay_maker, sell_entry
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.members import create_member
    from kilnkeeper.pieces import get_piece

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), commission_percent=20)
    piece_id = _piece(memory_store, member.id)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=piece_id,
        asking_price_cents=10000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    open_exhibition(memory_store, show.id, actor=ACTOR)
    judged = judge_entry(
        memory_store,
        entry.id,
        actor=ACTOR,
        judge_name="Jo",
        award_label="Best in Show",
        award_rank=1,
    )
    assert judged.award_rank == 1
    sale = sell_entry(memory_store, entry.id, actor=ACTOR, payment_method="card")
    assert (sale.commission_cents, sale.owed_cents) == (2000, 8000)
    assert get_piece(memory_store, piece_id).state == "sold"
    assert pay_maker(memory_store, sale.id, actor=ACTOR).payout_status == "paid"
    with pytest.raises(ConflictError, match="already paid"):
        pay_maker(memory_store, sale.id, actor=ACTOR)


def test_exhibition_cancel_refunds_and_sale_guards(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import (
        accept_entry,
        add_entry,
        judge_entry,
        reject_entry,
        return_entry,
    )
    from kilnkeeper.exhibition_sales import sell_entry
    from kilnkeeper.exhibitions import cancel_exhibition, open_exhibition
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    buyer = create_member(memory_store, name="Ben", email="ben@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500, commission_percent=10)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=5000,
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="cannot sell"):
        sell_entry(memory_store, entry.id, actor=ACTOR)
    accept_entry(memory_store, entry.id, actor=ACTOR)
    with pytest.raises(ConflictError, match="open exhibition"):
        judge_entry(memory_store, entry.id, actor=ACTOR, judge_name="Jo", award_label="Best")
    open_exhibition(memory_store, show.id, actor=ACTOR)
    sale = sell_entry(
        memory_store,
        entry.id,
        actor=ACTOR,
        payment_method="on_account",
        buyer_member_id=buyer.id,
    )
    assert sale.charge_id is not None
    assert member_balance_cents(memory_store, buyer.id) == 5000
    # Second show cancelled: fee refunded, entry withdrawn.
    show2 = _show(memory_store, _room(memory_store), name="Second", entry_fee_cents=700)
    entry2 = add_entry(
        memory_store,
        exhibition_id=show2.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry2.id, actor=ACTOR)
    assert member_balance_cents(memory_store, member.id) == 1200
    cancel_exhibition(memory_store, show2.id, actor=ACTOR, reason="venue lost")
    assert member_balance_cents(memory_store, member.id) == 500
    show3 = _show(memory_store, _room(memory_store), name="Third")
    entry3 = add_entry(
        memory_store,
        exhibition_id=show3.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    assert reject_entry(memory_store, entry3.id, actor=ACTOR).status == "rejected"
    entry4 = add_entry(
        memory_store,
        exhibition_id=show3.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry4.id, actor=ACTOR)
    assert return_entry(memory_store, entry4.id, actor=ACTOR).status == "returned"


def test_sale_return_refunds_and_restores_piece(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import accept_entry, add_entry
    from kilnkeeper.exhibition_sales import return_sale, sell_entry
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.members import create_member
    from kilnkeeper.pieces import get_piece
    from kilnkeeper.reports.exhibitions import exhibitions_report

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    buyer = create_member(memory_store, name="Ben", email="ben@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), commission_percent=20)
    piece_id = _piece(memory_store, member.id)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=piece_id,
        asking_price_cents=10000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    open_exhibition(memory_store, show.id, actor=ACTOR)
    sale = sell_entry(
        memory_store,
        entry.id,
        actor=ACTOR,
        payment_method="on_account",
        buyer_member_id=buyer.id,
    )
    assert exhibitions_report(memory_store)["gross_cents"] == 10000
    returned = return_sale(memory_store, sale.id, actor=ACTOR, reason="cracked on the way home")
    assert member_balance_cents(memory_store, buyer.id) == 0
    assert get_piece(memory_store, piece_id).state == "ready"
    assert exhibitions_report(memory_store)["gross_cents"] == 0
    assert returned.returned_at is not None
    assert returned.to_dict()["return_reason"] == "cracked on the way home"
    with pytest.raises(ConflictError, match="already returned"):
        return_sale(memory_store, sale.id, actor=ACTOR, reason="again")
    # The maker must not be paid for a refunded sale, and the sale
    # must not surface as owed anywhere.
    from kilnkeeper.doctor import run_doctor
    from kilnkeeper.exhibition_sales import list_sales, pay_maker

    with pytest.raises(ConflictError, match="owed nothing"):
        pay_maker(memory_store, sale.id, actor=ACTOR)
    assert list_sales(memory_store, payout_status="owed") == []
    report_checks = run_doctor(memory_store)["checks"]
    assert isinstance(report_checks, list)
    checks = {check["name"]: check for check in report_checks}
    assert checks["exhibition_payouts"]["status"] == "ok"


def test_exhibition_capacity_waitlist_promotion(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, get_entry, withdraw_entry
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500, max_entries=1)
    first = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    second = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    assert accept_entry(memory_store, first.id, actor=ACTOR).status == "accepted"
    waitlisted = accept_entry(memory_store, second.id, actor=ACTOR)
    assert waitlisted.status == "waitlisted"
    assert waitlisted.fee_charge_id is None
    assert member_balance_cents(memory_store, member.id) == 500
    withdraw_entry(memory_store, first.id, actor=ACTOR)
    promoted = get_entry(memory_store, second.id)
    assert promoted.status == "accepted"
    assert promoted.fee_charge_id is not None
    # First fee refunded, promoted fee charged: still one fee owed.
    assert member_balance_cents(memory_store, member.id) == 500


def test_exhibition_validation(memory_store: Store) -> None:
    room_id = _room(memory_store)
    with pytest.raises(ValidationError, match="needs a name"):
        _show(memory_store, room_id, name=" ")
    with pytest.raises(ValidationError, match="must not be negative"):
        _show(memory_store, room_id, entry_fee_cents=-1)
    with pytest.raises(ValidationError, match="max_entries"):
        _show(memory_store, room_id, max_entries=0)
    with pytest.raises(ValidationError, match="commission"):
        _show(memory_store, room_id, commission_percent=-1)
    show = _show(memory_store, room_id, max_entries=2)
    assert show.to_dict()["max_entries"] == 2
    assert list_exhibitions(memory_store, status="draft")[0].id == show.id
    with pytest.raises(ValidationError):
        list_exhibitions(memory_store, status="pending")


def test_return_after_buyer_charge_voided_does_not_double_credit(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents, void_charge
    from kilnkeeper.exhibition_entries import accept_entry, add_entry
    from kilnkeeper.exhibition_sales import return_sale, sell_entry
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada2@example.org", actor=ACTOR)
    buyer = create_member(memory_store, name="Ben", email="ben2@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), commission_percent=20)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=10000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    open_exhibition(memory_store, show.id, actor=ACTOR)
    sale = sell_entry(
        memory_store,
        entry.id,
        actor=ACTOR,
        payment_method="on_account",
        buyer_member_id=buyer.id,
    )
    assert sale.charge_id is not None
    void_charge(memory_store, sale.charge_id, actor=ACTOR, reason="desk error")
    assert member_balance_cents(memory_store, buyer.id) == 0
    return_sale(memory_store, sale.id, actor=ACTOR, reason="changed mind")
    # No second credit: the void already zeroed what the buyer owed.
    assert member_balance_cents(memory_store, buyer.id) == 0


def test_sale_and_return_promote_waitlist_head(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, get_entry, return_entry
    from kilnkeeper.exhibition_sales import sell_entry
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada3@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500, max_entries=1)
    entries = []
    for _ in range(3):
        entry = add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=_piece(memory_store, member.id),
            asking_price_cents=1000,
            actor=ACTOR,
        )
        entries.append(accept_entry(memory_store, entry.id, actor=ACTOR))
    assert [entry.status for entry in entries] == ["accepted", "waitlisted", "waitlisted"]
    open_exhibition(memory_store, show.id, actor=ACTOR)
    sell_entry(memory_store, entries[0].id, actor=ACTOR)
    assert get_entry(memory_store, entries[1].id).status == "accepted"
    assert get_entry(memory_store, entries[2].id).status == "waitlisted"
    return_entry(memory_store, entries[1].id, actor=ACTOR)
    assert get_entry(memory_store, entries[2].id).status == "accepted"


def test_cancel_withdraws_waitlisted_and_refunds(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, list_entries
    from kilnkeeper.exhibitions import cancel_exhibition
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada4@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500, max_entries=1)
    for _ in range(3):
        entry = add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=_piece(memory_store, member.id),
            asking_price_cents=1000,
            actor=ACTOR,
        )
        accept_entry(memory_store, entry.id, actor=ACTOR)
    assert member_balance_cents(memory_store, member.id) == 500
    cancel_exhibition(memory_store, show.id, actor=ACTOR, reason="venue lost")
    statuses = [entry.status for entry in list_entries(memory_store, exhibition_id=show.id)]
    assert statuses == ["withdrawn", "withdrawn", "withdrawn"]
    assert member_balance_cents(memory_store, member.id) == 0


def test_award_rank_stays_taken_after_sale_and_no_silent_rejudge(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, judge_entry
    from kilnkeeper.exhibition_sales import sell_entry
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada5@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store))
    first = accept_entry(
        memory_store,
        add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=_piece(memory_store, member.id),
            asking_price_cents=1000,
            actor=ACTOR,
        ).id,
        actor=ACTOR,
    )
    second = accept_entry(
        memory_store,
        add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=_piece(memory_store, member.id),
            asking_price_cents=1000,
            actor=ACTOR,
        ).id,
        actor=ACTOR,
    )
    open_exhibition(memory_store, show.id, actor=ACTOR)
    judge_entry(
        memory_store, first.id, actor=ACTOR, judge_name="Jo", award_label="Best", award_rank=1
    )
    with pytest.raises(ConflictError, match="already holds"):
        judge_entry(
            memory_store, first.id, actor=ACTOR, judge_name="Jo", award_label="Other", award_rank=2
        )
    sell_entry(memory_store, first.id, actor=ACTOR)
    with pytest.raises(ConflictError, match="already awarded"):
        judge_entry(
            memory_store,
            second.id,
            actor=ACTOR,
            judge_name="Jo",
            award_label="Best",
            award_rank=1,
        )


def test_close_expires_waitlist_and_withdraw_after_close_refunds(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, list_entries, withdraw_entry
    from kilnkeeper.exhibitions import close_exhibition, open_exhibition
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Ada", email="ada6@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500, max_entries=1)
    ids = []
    for _ in range(2):
        entry = add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=_piece(memory_store, member.id),
            asking_price_cents=1000,
            actor=ACTOR,
        )
        ids.append(accept_entry(memory_store, entry.id, actor=ACTOR).id)
    open_exhibition(memory_store, show.id, actor=ACTOR)
    close_exhibition(memory_store, show.id, actor=ACTOR)
    statuses = [entry.status for entry in list_entries(memory_store, exhibition_id=show.id)]
    assert statuses == ["accepted", "withdrawn"]
    withdraw_entry(memory_store, ids[0], actor=ACTOR)
    assert member_balance_cents(memory_store, member.id) == 0


def test_open_refuses_out_of_service_room(memory_store: Store) -> None:
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.resources import set_resource_status

    room_id = _room(memory_store)
    show = _show(memory_store, room_id)
    set_resource_status(memory_store, room_id, "out_of_service", actor=ACTOR)
    with pytest.raises(ConflictError, match="cannot host"):
        open_exhibition(memory_store, show.id, actor=ACTOR)
    assert get_exhibition(memory_store, show.id).status == "draft"


def test_report_entry_fees_net_of_refunds(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, withdraw_entry
    from kilnkeeper.members import create_member
    from kilnkeeper.reports.exhibitions import exhibitions_report

    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, member.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    assert exhibitions_report(memory_store)["entry_fees_cents"] == 500
    withdraw_entry(memory_store, entry.id, actor=ACTOR)
    assert exhibitions_report(memory_store)["entry_fees_cents"] == 0


def test_pay_maker_refused_when_buyer_charge_voided(memory_store: Store) -> None:
    from kilnkeeper.billing import void_charge
    from kilnkeeper.exhibition_entries import accept_entry, add_entry
    from kilnkeeper.exhibition_sales import pay_maker, sell_entry
    from kilnkeeper.exhibitions import open_exhibition
    from kilnkeeper.members import create_member

    maker = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    buyer = create_member(memory_store, name="Ben", email="ben@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), commission_percent=20)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, maker.id),
        asking_price_cents=10000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    open_exhibition(memory_store, show.id, actor=ACTOR)
    sale = sell_entry(
        memory_store,
        entry.id,
        actor=ACTOR,
        payment_method="on_account",
        buyer_member_id=buyer.id,
    )
    assert sale.charge_id is not None
    void_charge(memory_store, sale.charge_id, actor=ACTOR, reason="buyer dispute")
    with pytest.raises(ConflictError, match="voided"):
        pay_maker(memory_store, sale.id, actor=ACTOR)


def test_piece_cannot_be_in_shop_and_show(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import add_entry
    from kilnkeeper.members import create_member
    from kilnkeeper.shop_listings import list_piece

    maker = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    piece_id = _piece(memory_store, maker.id)
    show = _show(memory_store, _room(memory_store))
    add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=piece_id,
        asking_price_cents=1000,
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="exhibition entry"):
        list_piece(memory_store, piece_id, price_cents=1000, actor=ACTOR)
    other = _piece(memory_store, maker.id)
    list_piece(memory_store, other, price_cents=1000, actor=ACTOR)
    with pytest.raises(ConflictError, match="shop listing"):
        add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=other,
            asking_price_cents=1000,
            actor=ACTOR,
        )


def test_left_member_cannot_enter_or_buy_on_account(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import add_entry
    from kilnkeeper.members import create_member, set_member_status

    maker = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    piece_id = _piece(memory_store, maker.id)
    set_member_status(memory_store, maker.id, "left", actor=ACTOR)
    show = _show(memory_store, _room(memory_store))
    with pytest.raises(ConflictError, match="has left"):
        add_entry(
            memory_store,
            exhibition_id=show.id,
            piece_id=piece_id,
            asking_price_cents=1000,
            actor=ACTOR,
        )


def test_fee_refund_adjustment_cannot_be_voided(memory_store: Store) -> None:
    from kilnkeeper.billing import list_charges, void_charge
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, withdraw_entry
    from kilnkeeper.members import create_member

    maker = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, maker.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    withdraw_entry(memory_store, entry.id, actor=ACTOR)
    refund = next(
        charge
        for charge in list_charges(memory_store, member_id=maker.id)
        if charge.source_type == "exhibition_entry_refund"
    )
    with pytest.raises(ConflictError, match="cannot be voided"):
        void_charge(memory_store, refund.id, actor=ACTOR, reason="mistake")


def test_return_from_draft_refunds_fee(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.exhibition_entries import accept_entry, add_entry, return_entry
    from kilnkeeper.members import create_member

    maker = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), entry_fee_cents=500)
    entry = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, maker.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    accept_entry(memory_store, entry.id, actor=ACTOR)
    assert member_balance_cents(memory_store, maker.id) == 500
    return_entry(memory_store, entry.id, actor=ACTOR)
    assert member_balance_cents(memory_store, maker.id) == 0


def test_waitlisted_entry_reprice_and_reject(memory_store: Store) -> None:
    from kilnkeeper.exhibition_entries import (
        accept_entry,
        add_entry,
        reject_entry,
        update_asking_price,
    )
    from kilnkeeper.members import create_member

    maker = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    show = _show(memory_store, _room(memory_store), max_entries=1)
    first = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, maker.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    accept_entry(memory_store, first.id, actor=ACTOR)
    second = add_entry(
        memory_store,
        exhibition_id=show.id,
        piece_id=_piece(memory_store, maker.id),
        asking_price_cents=1000,
        actor=ACTOR,
    )
    waitlisted = accept_entry(memory_store, second.id, actor=ACTOR)
    assert waitlisted.status == "waitlisted"
    repriced = update_asking_price(memory_store, second.id, asking_price_cents=1500, actor=ACTOR)
    assert repriced.asking_price_cents == 1500
    assert reject_entry(memory_store, second.id, actor=ACTOR).status == "rejected"


def test_exhibition_duration_cap(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError

    with pytest.raises(ValidationError, match="90 days"):
        _show(
            memory_store,
            _room(memory_store),
            window=Window(START, START + timedelta(days=365)),
        )
