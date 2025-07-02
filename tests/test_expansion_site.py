"""Expansion slices: polling station, snow clearance, seeding."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from rinkline import polling_station, snow_clearance, tournament_seeding
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Store


def _station(store: Store) -> int:
    station = store.add(
        "polling_stations",
        election_name="Borough by-election",
        returning_officer_email="ro@council.example",
        opens_at="2027-05-06T07:00:00Z",
        closes_at="2027-05-06T22:00:00Z",
        clear_by="2027-05-06T23:30:00Z",
        booths_required=6,
        electorate=4_000,
        fee_cents=80_000,
    )
    return int(station["id"])


def _pass_checks(store: Store, station_id: int) -> None:
    for kind in polling_station.REQUIRED_CHECKS:
        store.add(
            "polling_checks",
            station_id=station_id,
            check_kind=kind,
            result="pass",
            checked_at="2027-05-06T06:00:00Z",
            checker_name="manager-one",
        )


def test_polling_open_custody_turnout_and_clear(store: Store) -> None:
    assert polling_station.turnout_basis_points(1_000, 4_000) == 2_500
    assert (
        polling_station.late_clear_cents("2027-05-06T23:30:00Z", "2027-05-07T01:10:00Z") == 15_000
    )
    assert polling_station.booth_shortfall(6, 4) == 2
    station_id = _station(store)
    with pytest.raises(ConflictError, match="booth"):
        polling_station.open_station(store, station_id, "2027-05-06T06:30:00Z")
    polling_station.deliver_booths(store, station_id, 6)
    with pytest.raises(ConflictError, match="access checks"):
        polling_station.open_station(store, station_id, "2027-05-06T06:30:00Z")
    _pass_checks(store, station_id)
    polling_station.open_station(store, station_id, "2027-05-06T06:45:00Z")
    box = store.add("ballot_boxes", station_id=station_id, seal_number="SEAL-1", holder_name="Ana")
    box_id = int(box["id"])
    with pytest.raises(ConflictError, match="already checked in"):
        store.add("ballot_boxes", station_id=station_id, seal_number="SEAL-1", holder_name="Bo")
    with pytest.raises(ValidationError, match="seal mismatch"):
        polling_station.move_box(store, box_id, "Ana", "Bo", "SEAL-2", "2027-05-06T12:00:00Z")
    with pytest.raises(ConflictError, match="held by"):
        polling_station.move_box(store, box_id, "Cy", "Bo", "SEAL-1", "2027-05-06T12:00:00Z")
    polling_station.move_box(store, box_id, "Ana", "Bo", "SEAL-1", "2027-05-06T12:00:00Z")
    polling_station.record_tally(store, station_id, "2027-05-06T12:00:00Z", 900, "operator-one")
    with pytest.raises(ValidationError, match="electorate"):
        polling_station.record_tally(
            store, station_id, "2027-05-06T13:00:00Z", 3_200, "operator-one"
        )
    polling_station.record_tally(store, station_id, "2027-05-06T22:00:00Z", 1_100, "operator-one")
    position = polling_station.station_position(store, station_id)
    assert position["voters"] == 2_000
    assert position["turnout_basis_points"] == 5_000
    with pytest.raises(ConflictError, match="not yet at the count"):
        polling_station.close_station(store, station_id, "2027-05-06T22:05:00Z")
    polling_station.send_to_count(store, box_id, "Bo", "SEAL-1", "2027-05-06T22:10:00Z")
    polling_station.close_station(store, station_id, "2027-05-06T22:15:00Z")
    with pytest.raises(ValidationError, match="exactly 95000"):
        polling_station.clear_station(store, station_id, "2027-05-07T01:10:00Z", 80_000)
    cleared = polling_station.clear_station(store, station_id, "2027-05-07T01:10:00Z", 95_000)
    assert cleared["late_clear_cents"] == 15_000
    summary = polling_station.polling_summary(
        store, datetime(2027, 5, 1, tzinfo=UTC), datetime(2027, 6, 1, tzinfo=UTC)
    )
    assert summary["turnout_basis_points"] == 5_000
    assert summary["custody_moves"] == 2
    assert summary["paid_cents"] == 95_000


def test_polling_window_must_sit_in_one_day(store: Store) -> None:
    with pytest.raises(ValidationError, match="one calendar day"):
        store.add(
            "polling_stations",
            election_name="Overnight poll",
            returning_officer_email="ro@council.example",
            opens_at="2027-05-06T20:00:00Z",
            closes_at="2027-05-07T06:00:00Z",
            clear_by="2027-05-07T08:00:00Z",
            booths_required=2,
            electorate=500,
            fee_cents=10_000,
        )


def _contract(store: Store) -> int:
    contract = store.add(
        "snow_contracts",
        contractor_name="Clearway Ltd",
        contractor_email="ops@clearway.example",
        zones="car_park,fire_lane,footpaths",
        season_starts_at="2027-11-01T00:00:00Z",
        season_ends_at="2028-03-31T00:00:00Z",
        trigger_mm=50,
        visit_rate_cents=40_001,
        response_minutes=120,
        salt_allowance_kg=1_000,
    )
    return int(contract["id"])


def test_snow_visit_rates_fire_lane_salt_and_payment(store: Store) -> None:
    assert snow_clearance.visit_rate_cents(40_001, 60, 50) == 40_001
    assert snow_clearance.visit_rate_cents(40_001, 30, 50) == 20_000
    assert snow_clearance.late_credit_cents(40_000, 121, 120) == 4_000
    assert snow_clearance.late_credit_cents(40_000, 120, 120) == 0
    assert snow_clearance.parse_zones("car_park, fire_lane") == ("car_park", "fire_lane")
    with pytest.raises(ValidationError, match="unknown zones"):
        snow_clearance.parse_zones("car_park,moon")
    contract_id = _contract(store)
    visit = snow_clearance.log_visit(
        store,
        contract_id,
        "2027-12-10T05:00:00Z",
        "2027-12-10T08:00:00Z",
        "2027-12-10T09:30:00Z",
        80,
        "car_park,footpaths",
        400,
    )
    assert visit["kind"] == "triggered"
    assert visit["status"] == "incomplete"
    assert visit["payable_cents"] == 0
    with pytest.raises(ValidationError, match="fire_lane"):
        snow_clearance.complete_visit(store, int(visit["id"]), "footpaths")
    snow_clearance.complete_visit(store, int(visit["id"]), "fire_lane")
    # Three hours response against a two-hour contract: ten percent back.
    assert snow_clearance.visit_payable_cents(store, int(visit["id"])) == 36_001
    early = snow_clearance.log_visit(
        store,
        contract_id,
        "2027-12-12T05:00:00Z",
        "2027-12-12T06:00:00Z",
        "2027-12-12T07:00:00Z",
        30,
        "car_park,fire_lane,footpaths",
        500,
    )
    assert early["kind"] == "precautionary"
    assert early["payable_cents"] == 20_000
    with pytest.raises(ValidationError, match="salt allowance"):
        snow_clearance.log_visit(
            store,
            contract_id,
            "2027-12-14T05:00:00Z",
            "2027-12-14T06:00:00Z",
            "2027-12-14T07:00:00Z",
            90,
            "car_park,fire_lane",
            200,
        )
    snow_clearance.approve_salt_topup(
        store, contract_id, 500, "2027-12-14T04:00:00Z", "manager-one"
    )
    snow_clearance.log_visit(
        store,
        contract_id,
        "2027-12-14T05:00:00Z",
        "2027-12-14T06:00:00Z",
        "2027-12-14T07:00:00Z",
        90,
        "car_park,fire_lane",
        200,
    )
    position = snow_clearance.contract_position(store, contract_id)
    assert position["payable_cents"] == 36_001 + 20_000 + 40_001
    assert position["salt_used_kg"] == 1_100
    assert position["salt_allowance_kg"] == 1_500
    with pytest.raises(ValidationError, match="outstanding"):
        snow_clearance.pay_contract(
            store, contract_id, 96_003, "2028-01-05T09:00:00Z", "manager-one"
        )
    snow_clearance.pay_contract(store, contract_id, 96_002, "2028-01-05T09:00:00Z", "manager-one")
    with pytest.raises(ConflictError, match="season runs until"):
        snow_clearance.close_contract(store, contract_id, "2028-02-01T09:00:00Z")
    snow_clearance.close_contract(store, contract_id, "2028-04-01T09:00:00Z")
    summary = snow_clearance.snow_summary(
        store, datetime(2027, 11, 1, tzinfo=UTC), datetime(2028, 5, 1, tzinfo=UTC)
    )
    assert summary["visits"] == 3
    assert summary["deepest_mm"] == 90
    assert summary["paid_cents"] == 96_002


def _pool(store: Store, bracket: int = 8) -> int:
    pool = store.add(
        "seeding_pools",
        tournament_name="Winter Cup",
        division="adult",
        bracket_size=bracket,
        entries_close_at="2027-01-10T18:00:00Z",
    )
    return int(pool["id"])


def test_seeding_order_byes_draw_and_reserve(store: Store) -> None:
    assert tournament_seeding.bracket_pairs(8) == ((1, 8), (2, 7), (3, 6), (4, 5))
    assert tournament_seeding.bye_count(8, 6) == 2
    with pytest.raises(ValidationError, match="bracket_size"):
        tournament_seeding.bye_count(7, 6)
    pool_id = _pool(store)
    names = [("Ana", 900), ("Bo", 800), ("Cy", 800), ("Di", 700), ("Ed", 600), ("Fi", 500)]
    ids = {}
    for index, (name, points) in enumerate(names):
        row = tournament_seeding.enter_pool(
            store, pool_id, name, points, f"2027-01-0{index + 1}T09:00:00Z"
        )
        ids[name] = int(row["id"])
    # Cy beat Bo head to head, so Cy takes seed two on equal points.
    tournament_seeding.record_meeting(store, pool_id, ids["Cy"], ids["Bo"], "2026-12-20T19:00:00Z")
    with pytest.raises(ConflictError, match="entries run until"):
        tournament_seeding.lock_pool(store, pool_id, "2027-01-09T09:00:00Z")
    tournament_seeding.lock_pool(store, pool_id, "2027-01-10T19:00:00Z")
    assert store.get("seeding_entrants", ids["Ana"])["seed"] == 1
    assert store.get("seeding_entrants", ids["Cy"])["seed"] == 2
    assert store.get("seeding_entrants", ids["Bo"])["seed"] == 3
    reserve = tournament_seeding.enter_pool(store, pool_id, "Gil", 400, "2027-01-11T09:00:00Z")
    assert reserve["status"] == "reserve"
    draw = tournament_seeding.draw_bracket(store, pool_id)
    assert draw["byes"] == 2
    pairs = draw["pairs"]
    assert pairs[0]["upper"] == "Ana"
    assert pairs[0]["bye"] is True
    assert pairs[2]["upper"] == "Bo"
    assert pairs[2]["lower"] == "Fi"
    assert pairs[3]["upper"] == "Di"
    assert pairs[3]["lower"] == "Ed"
    outcome = tournament_seeding.replace_withdrawal(store, ids["Di"], "2027-01-12T09:00:00Z")
    assert outcome == {"withdrawn": "Di", "replacement": "Gil"}
    assert store.get("seeding_entrants", int(reserve["id"]))["seed"] == 4
    summary = tournament_seeding.seeding_summary(
        store, datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)
    )
    assert summary["entrants"] == 7
    assert summary["withdrawals"] == 1
    assert summary["meetings"] == 1


def test_seeding_points_dispute_before_and_after_lock(store: Store) -> None:
    pool_id = _pool(store, bracket=4)
    ana = tournament_seeding.enter_pool(store, pool_id, "Ana", 500, "2027-01-02T09:00:00Z")
    tournament_seeding.enter_pool(store, pool_id, "Bo", 600, "2027-01-02T10:00:00Z")
    dispute = tournament_seeding.lodge_dispute(
        store, int(ana["id"]), "2027-01-05T09:00:00Z", "Regional final points missing", 650
    )
    tournament_seeding.resolve_dispute(store, int(dispute["id"]), True)
    assert store.get("seeding_entrants", int(ana["id"]))["points"] == 650
    tournament_seeding.lock_pool(store, pool_id, "2027-01-10T19:00:00Z")
    assert store.get("seeding_entrants", int(ana["id"]))["seed"] == 1
    late = tournament_seeding.lodge_dispute(
        store, int(ana["id"]), "2027-01-11T09:00:00Z", "Another result surfaced late", 700
    )
    assert late["status"] == "too_late"
    assert store.get("seeding_entrants", int(ana["id"]))["points"] == 650
