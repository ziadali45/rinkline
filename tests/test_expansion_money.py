"""Expansion slices: charity skateathon, film hire, ticket resale."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from rinkline import charity_skateathon, film_location, ticket_resale
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Store


def _event(store: Store) -> int:
    event = charity_skateathon.create_event(
        store,
        "Spring laps",
        "Childrens Hospice",
        "Main sheet",
        "2027-03-06T09:00:00Z",
        "2027-03-06T13:00:00Z",
        200,
        500_000,
    )
    store.transition("skateathons", int(event["id"]), "open")
    return int(event["id"])


def test_skateathon_pledge_cap_gift_aid_and_collection(store: Store) -> None:
    assert charity_skateathon.pledge_due_cents(250, 40, 8_000) == 8_000
    assert charity_skateathon.pledge_due_cents(250, 20, 8_000) == 5_000
    assert charity_skateathon.gift_aid_cents(5_001, 2_500, True) == 1_250
    assert charity_skateathon.gift_aid_cents(5_001, 2_500, False) == 0
    assert charity_skateathon.verified_ceiling(41) == 62
    assert charity_skateathon.distance_metres(40, 200) == 8_000
    with pytest.raises(ValidationError, match="below one lap"):
        charity_skateathon.pledge_due_cents(250, 1, 200)
    event_id = _event(store)
    skater = charity_skateathon.register_skater(store, event_id, "Ana", "ana@example.com", 40)
    skater_id = int(skater["id"])
    with pytest.raises(ConflictError, match="already skating"):
        charity_skateathon.register_skater(store, event_id, "Ana Two", "ANA@example.com", 10)
    with pytest.raises(ValidationError, match="cannot sponsor their own"):
        charity_skateathon.add_pledge(
            store, skater_id, "Ana", "ana@example.com", 250, 8_000, True, "2027-03-01T09:00:00Z"
        )
    pledge = charity_skateathon.add_pledge(
        store, skater_id, "Bo", "bo@example.com", 250, 8_000, True, "2027-03-01T09:00:00Z"
    )
    pledge_id = int(pledge["id"])
    with pytest.raises(ConflictError, match="nothing is owed"):
        charity_skateathon.collect_pledge(
            store, pledge_id, 100, "2027-03-07T09:00:00Z", "card", "manager-one"
        )
    store.transition("skateathon_skaters", skater_id, "skating")
    with pytest.raises(ValidationError, match="ceiling"):
        charity_skateathon.finish_skater(store, skater_id, 61, "2027-03-06T12:00:00Z")
    charity_skateathon.finish_skater(store, skater_id, 40, "2027-03-06T12:00:00Z")
    position = charity_skateathon.pledge_position(store, pledge_id)
    assert position["due_cents"] == 8_000
    assert position["capped"] is True
    assert position["gift_aid_cents"] == 2_000
    with pytest.raises(ValidationError, match="outstanding"):
        charity_skateathon.collect_pledge(
            store, pledge_id, 8_001, "2027-03-07T09:00:00Z", "card", "manager-one"
        )
    charity_skateathon.collect_pledge(
        store, pledge_id, 3_000, "2027-03-07T09:00:00Z", "card", "manager-one"
    )
    charity_skateathon.collect_pledge(
        store, pledge_id, 5_000, "2027-03-08T09:00:00Z", "transfer", "manager-one"
    )
    assert store.get("skateathon_pledges", pledge_id)["status"] == "settled"
    charity_skateathon.complete_event(store, event_id, "2027-03-06T13:30:00Z")
    summary = charity_skateathon.skateathon_summary(
        store, datetime(2027, 3, 1, tzinfo=UTC), datetime(2027, 4, 1, tzinfo=UTC)
    )
    assert summary["collected_cents"] == 8_000
    assert summary["verified_laps"] == 40
    assert summary["pledges_settled"] == 1


def test_skateathon_window_and_completion_guards(store: Store) -> None:
    with pytest.raises(ValidationError, match="at least 60"):
        charity_skateathon.create_event(
            store,
            "Dash",
            "Hospice",
            "Main",
            "2027-03-06T09:00:00Z",
            "2027-03-06T09:30:00Z",
            200,
            10_000,
        )
    event_id = _event(store)
    charity_skateathon.register_skater(store, event_id, "Cy", "cy@example.com", 10)
    with pytest.raises(ConflictError, match="still on the ice"):
        charity_skateathon.complete_event(store, event_id, "2027-03-06T14:00:00Z")


def _shoot(store: Store, area: str = "lobby", crew: int = 60) -> int:
    shoot = store.add(
        "film_shoots",
        production_company="Northlight Films",
        contact_email="loc@northlight.example",
        area=area,
        starts_at="2027-04-10T06:00:00Z",
        ends_at="2027-04-11T07:00:00Z",
        crew_size=crew,
        daily_fee_cents=100_000,
        contracted_power_tenths_kw=500,
    )
    return int(shoot["id"])


def test_film_hire_quote_deposit_damage_and_wrap(store: Store) -> None:
    assert film_location.shoot_days("2027-04-10T06:00:00Z", "2027-04-11T07:00:00Z") == 3
    assert film_location.hire_cents(3, 100_000, 60) == 375_000
    assert film_location.hire_cents(3, 100_000, 50) == 300_000
    assert film_location.deposit_cents(375_001) == 112_501
    shoot_id = _shoot(store)
    quote = film_location.quote_shoot(store, shoot_id)
    assert quote["hire_cents"] == 375_000
    assert quote["deposit_cents"] == 112_500
    with pytest.raises(ConflictError, match="already booked"):
        _shoot(store)
    with pytest.raises(ConflictError, match="deposit is"):
        film_location.book_shoot(store, shoot_id)
    film_location.pay_shoot(
        store, shoot_id, 112_500, "2027-04-01T09:00:00Z", "transfer", "manager-one"
    )
    film_location.book_shoot(store, shoot_id)
    store.transition("film_shoots", shoot_id, "shooting")
    for hour in ("08", "09", "10"):
        film_location.log_power(store, shoot_id, f"2027-04-10T{hour}:00:00Z", 600, "operator-one")
    damage = store.add(
        "film_damage",
        shoot_id=shoot_id,
        reported_at="2027-04-10T12:00:00Z",
        description="Scuffed lobby paint by the doors",
        assessed_cents=20_000,
    )
    position = film_location.shoot_position(store, shoot_id)
    assert position["over_draw_readings"] == 3
    assert position["excess_charge_cents"] == 25_000
    assert position["outstanding_cents"] == 375_000 + 20_000 + 25_000 - 112_500
    with pytest.raises(ConflictError, match="still owes"):
        film_location.wrap_shoot(store, shoot_id, "2027-04-11T08:00:00Z")
    store.transition("film_damage", int(damage["id"]), "waived")
    film_location.pay_shoot(
        store, shoot_id, 287_500, "2027-04-11T08:00:00Z", "transfer", "manager-one"
    )
    film_location.wrap_shoot(store, shoot_id, "2027-04-11T09:00:00Z")
    summary = film_location.film_summary(
        store, datetime(2027, 4, 1, tzinfo=UTC), datetime(2027, 5, 1, tzinfo=UTC)
    )
    assert summary["hire_cents"] == 375_000
    assert summary["over_draw_shoots"] == 1


def test_film_cancel_refund_week_rule(store: Store) -> None:
    assert (
        film_location.cancel_refund_cents(10_000, "2027-04-10T06:00:00Z", "2027-04-01T06:00:00Z")
        == 10_000
    )
    assert (
        film_location.cancel_refund_cents(10_000, "2027-04-10T06:00:00Z", "2027-04-05T06:00:00Z")
        == 0
    )
    shoot_id = _shoot(store, area="roof", crew=10)
    film_location.pay_shoot(store, shoot_id, 90_000, "2027-04-01T09:00:00Z", "card", "manager-one")
    cancelled = film_location.cancel_shoot(store, shoot_id, "2027-04-02T09:00:00Z")
    assert cancelled["deposit_refund_cents"] == 90_000


def _listing(store: Store, price: int = 11_000, ref: str = "T-100") -> int:
    listing = ticket_resale.list_ticket(
        store,
        ref,
        "Playoff final",
        "2027-05-01T19:00:00Z",
        "Block C row 4 seat 9",
        10_000,
        price,
        "Ana",
        "ana@example.com",
        "2027-04-20T09:00:00Z",
    )
    return int(listing["id"])


def test_resale_cap_buy_payout_and_dispute(store: Store) -> None:
    assert ticket_resale.price_cap_cents(10_005) == 11_005
    assert ticket_resale.booking_fee_cents(11_000) == 550
    assert ticket_resale.seller_payout_cents(11_000) == 10_120
    with pytest.raises(ValidationError, match="cap"):
        _listing(store, price=11_001)
    listing_id = _listing(store)
    with pytest.raises(ConflictError, match="already listed"):
        _listing(store)
    with pytest.raises(ValidationError, match="own listing"):
        ticket_resale.buy_ticket(
            store, listing_id, "Ana", "ana@example.com", "2027-04-21T09:00:00Z"
        )
    sale = ticket_resale.buy_ticket(
        store, listing_id, "Bo", "bo@example.com", "2027-04-21T09:00:00Z"
    )
    sale_id = int(sale["id"])
    assert sale["total_charged_cents"] == 11_550
    with pytest.raises(ConflictError, match="payout waits"):
        ticket_resale.release_payout(store, sale_id, "2027-04-30T09:00:00Z")
    dispute = ticket_resale.lodge_dispute(
        store, sale_id, "2027-05-01T20:00:00Z", "Seat was already occupied on arrival"
    )
    ticket_resale.resolve_dispute(
        store, int(dispute["id"]), "buyer_refunded", "2027-05-03T09:00:00Z", "manager-one"
    )
    position = ticket_resale.sale_position(store, sale_id)
    assert position["status"] == "refunded"
    assert position["refund_cents"] == 11_550


def test_resale_payout_chain_cap_and_event_refund(store: Store) -> None:
    listing_id = _listing(store, ref="T-200")
    sale = ticket_resale.buy_ticket(
        store, listing_id, "Bo", "bo@example.com", "2027-04-21T09:00:00Z"
    )
    ticket_resale.release_payout(store, int(sale["id"]), "2027-05-01T19:30:00Z")
    payout = ticket_resale.pay_seller(store, int(sale["id"]), "2027-05-02T09:00:00Z", "manager-one")
    assert payout["amount_cents"] == 10_120
    second = _listing(store, ref="T-200")
    ticket_resale.buy_ticket(store, second, "Cy", "cy@example.com", "2027-04-22T09:00:00Z")
    with pytest.raises(ConflictError, match="already been resold"):
        _listing(store, ref="T-200")
    other = _listing(store, ref="T-300")
    ticket_resale.buy_ticket(store, other, "Di", "di@example.com", "2027-04-22T09:00:00Z")
    refund = ticket_resale.refund_event(store, "Playoff final", "2027-04-25T09:00:00Z")
    assert refund["sales_refunded"] == 2
    assert refund["refund_cents"] == 23_100
    summary = ticket_resale.resale_summary(
        store, datetime(2027, 4, 1, tzinfo=UTC), datetime(2027, 6, 1, tzinfo=UTC)
    )
    assert summary["sales"] == 3
    assert summary["payouts_cents"] == 10_120
    assert summary["average_markup_basis_points"] == 1_000
