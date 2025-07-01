"""Expansion edge cases: refusals and boundaries per slice."""

from __future__ import annotations

import pytest

from rinkline import (
    charity_skateathon,
    film_location,
    polling_station,
    snow_clearance,
    ticket_resale,
    tournament_seeding,
)
from rinkline.auth import PERMISSION_MAP
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Store


def test_expansion_sensitive_commands_need_manager() -> None:
    sensitive = (
        "skateathon pledges",
        "skateathon collect",
        "skateathon summary",
        "filmhire pay",
        "filmhire damage",
        "filmhire summary",
        "polling boxes",
        "polling box-move",
        "polling summary",
        "resale position",
        "resale disputes",
        "resale summary",
        "snow contracts",
        "snow visits",
        "snow summary",
        "seeding disputes",
        "seeding summary",
    )
    for command in sensitive:
        assert PERMISSION_MAP[command] == "manager", command
    assert PERMISSION_MAP["polling position"] == "viewer"
    assert PERMISSION_MAP["resale board"] == "viewer"
    assert PERMISSION_MAP["seeding entrants"] == "viewer"


def test_skateathon_waive_and_withdraw_paths(store: Store) -> None:
    event = charity_skateathon.create_event(
        store,
        "Night laps",
        "Hospice",
        "Pad sheet",
        "2027-03-06T18:00:00Z",
        "2027-03-06T21:00:00Z",
        150,
        100_000,
    )
    event_id = int(event["id"])
    skater = charity_skateathon.register_skater(store, event_id, "Ana", "ana@example.com", 20)
    pledge = charity_skateathon.add_pledge(
        store,
        int(skater["id"]),
        "Bo",
        "bo@example.com",
        100,
        5_000,
        False,
        "2027-03-01T09:00:00Z",
    )
    store.transition("skateathon_pledges", int(pledge["id"]), "waived")
    position = charity_skateathon.pledge_position(store, int(pledge["id"]))
    assert position["outstanding_cents"] == 0
    assert position["gift_aid_cents"] == 0
    store.transition("skateathon_skaters", int(skater["id"]), "withdrawn")
    with pytest.raises(ConflictError, match="withdrawn"):
        charity_skateathon.add_pledge(
            store,
            int(skater["id"]),
            "Cy",
            "cy@example.com",
            100,
            5_000,
            False,
            "2027-03-02T09:00:00Z",
        )
    # A withdrawn skater may register again under the same email.
    again = charity_skateathon.register_skater(store, event_id, "Ana", "ana@example.com", 15)
    assert again["status"] == "registered"


def test_film_area_clash_only_within_same_area(store: Store) -> None:
    def shoot(area: str, starts: str, ends: str) -> int:
        row = store.add(
            "film_shoots",
            production_company="Studio",
            contact_email="a@studio.example",
            area=area,
            starts_at=starts,
            ends_at=ends,
            crew_size=5,
            daily_fee_cents=10_000,
            contracted_power_tenths_kw=100,
        )
        return int(row["id"])

    shoot("ice", "2027-04-10T06:00:00Z", "2027-04-10T18:00:00Z")
    shoot("lobby", "2027-04-10T06:00:00Z", "2027-04-10T18:00:00Z")
    shoot("ice", "2027-04-10T18:00:00Z", "2027-04-11T06:00:00Z")
    with pytest.raises(ValidationError, match="fourteen"):
        shoot("roof", "2027-04-01T06:00:00Z", "2027-04-20T06:00:00Z")
    with pytest.raises(ValidationError, match="after it starts"):
        film_location.cancel_refund_cents(1_000, "2027-04-10T06:00:00Z", "2027-04-10T07:00:00Z")


def test_polling_failed_check_blocks_until_repassed(store: Store) -> None:
    station = store.add(
        "polling_stations",
        election_name="Parish poll",
        returning_officer_email="ro@council.example",
        opens_at="2027-05-06T07:00:00Z",
        closes_at="2027-05-06T22:00:00Z",
        clear_by="2027-05-06T23:00:00Z",
        booths_required=2,
        booths_delivered=2,
        electorate=800,
        fee_cents=20_000,
    )
    station_id = int(station["id"])
    for kind in polling_station.REQUIRED_CHECKS:
        store.add(
            "polling_checks",
            station_id=station_id,
            check_kind=kind,
            result="fail" if kind == "hearing_loop" else "pass",
            checked_at="2027-05-06T06:00:00Z",
            checker_name="manager-one",
        )
    with pytest.raises(ConflictError, match="hearing_loop"):
        polling_station.open_station(store, station_id, "2027-05-06T06:30:00Z")
    store.add(
        "polling_checks",
        station_id=station_id,
        check_kind="hearing_loop",
        result="pass",
        checked_at="2027-05-06T06:40:00Z",
        checker_name="manager-one",
    )
    polling_station.open_station(store, station_id, "2027-05-06T06:50:00Z")
    with pytest.raises(ConflictError, match="is open"):
        polling_station.open_station(store, station_id, "2027-05-06T08:00:00Z")


def test_resale_expired_listing_and_withdraw(store: Store) -> None:
    listing = ticket_resale.list_ticket(
        store,
        "T-900",
        "Cup game",
        "2027-05-01T19:00:00Z",
        "Block A seat 1",
        5_000,
        5_500,
        "Ana",
        "ana@example.com",
        "2027-04-20T09:00:00Z",
    )
    with pytest.raises(ConflictError, match="expired"):
        ticket_resale.buy_ticket(
            store, int(listing["id"]), "Bo", "bo@example.com", "2027-05-01T19:05:00Z"
        )
    assert store.get("resale_listings", int(listing["id"]))["status"] == "expired"
    other = ticket_resale.list_ticket(
        store,
        "T-901",
        "Cup game",
        "2027-05-01T19:00:00Z",
        "Block A seat 2",
        5_000,
        5_000,
        "Ana",
        "ana@example.com",
        "2027-04-20T09:00:00Z",
    )
    store.transition("resale_listings", int(other["id"]), "withdrawn")
    relisted = ticket_resale.list_ticket(
        store,
        "T-901",
        "Cup game",
        "2027-05-01T19:00:00Z",
        "Block A seat 2",
        5_000,
        5_200,
        "Ana",
        "ana@example.com",
        "2027-04-21T09:00:00Z",
    )
    assert relisted["status"] == "listed"
    assert relisted["resale_count"] == 0


def test_snow_visit_outside_season_and_zone_refused(store: Store) -> None:
    contract = store.add(
        "snow_contracts",
        contractor_name="Clearway Ltd",
        contractor_email="ops@clearway.example",
        zones="car_park,fire_lane",
        season_starts_at="2027-11-01T00:00:00Z",
        season_ends_at="2028-03-31T00:00:00Z",
        trigger_mm=50,
        visit_rate_cents=30_000,
        response_minutes=90,
        salt_allowance_kg=500,
    )
    contract_id = int(contract["id"])
    with pytest.raises(ValidationError, match="outside the contract season"):
        snow_clearance.log_visit(
            store,
            contract_id,
            "2027-10-10T05:00:00Z",
            "2027-10-10T06:00:00Z",
            "2027-10-10T07:00:00Z",
            80,
            "car_park,fire_lane",
            100,
        )
    with pytest.raises(ValidationError, match="not in this contract"):
        snow_clearance.log_visit(
            store,
            contract_id,
            "2027-12-10T05:00:00Z",
            "2027-12-10T06:00:00Z",
            "2027-12-10T07:00:00Z",
            80,
            "car_park,footpaths",
            100,
        )
    with pytest.raises(ValidationError, match="call, arrival, finish"):
        snow_clearance.log_visit(
            store,
            contract_id,
            "2027-12-10T05:00:00Z",
            "2027-12-10T04:00:00Z",
            "2027-12-10T07:00:00Z",
            80,
            "car_park,fire_lane",
            100,
        )


def test_seeding_walkover_after_first_match(store: Store) -> None:
    pool = store.add(
        "seeding_pools",
        tournament_name="Spring Cup",
        division="youth",
        bracket_size=4,
        entries_close_at="2027-01-10T18:00:00Z",
        first_match_at="2027-01-15T19:00:00Z",
    )
    pool_id = int(pool["id"])
    ana = tournament_seeding.enter_pool(store, pool_id, "Ana", 900, "2027-01-02T09:00:00Z")
    tournament_seeding.enter_pool(store, pool_id, "Bo", 800, "2027-01-02T10:00:00Z")
    tournament_seeding.lock_pool(store, pool_id, "2027-01-10T19:00:00Z")
    outcome = tournament_seeding.replace_withdrawal(store, int(ana["id"]), "2027-01-15T20:00:00Z")
    assert outcome["status"] == "walkover"
    with pytest.raises(ConflictError, match="already entered"):
        tournament_seeding.enter_pool(store, pool_id, "Bo", 100, "2027-01-16T09:00:00Z")
