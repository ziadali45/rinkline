"""Bound-SQL summary equivalence: volunteers, utilities, waste, boards.

These pin the exact results the whole-table implementations
returned — inclusive horizons, cancelled and void handling,
name/kind resolution for referenced rows only — after the
summary loads moved to bound SQL (``get_many``, ``list_compared``,
``between``, ``latest_by``). Dates are explicit throughout.
"""

from __future__ import annotations

from collections.abc import Callable

from rinkline import sponsor_boards, utilities, volunteers, waste
from rinkline.commands import Context
from rinkline.store import Record

Ctx = Callable[[str], Context]
WINDOW = {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}


def _volunteer(ctx: Ctx, name: str, email: str, expires: str) -> Record:
    return volunteers.add_volunteer(
        ctx("manager"),
        {
            "name": name,
            "email": email,
            "duty": "steward",
            "background_check_expires_at": expires,
            "induction_at": "2026-12-15T09:00:00Z",
        },
    )


def test_volunteers_hours_and_expiring_boundaries(ctx_factory: Ctx) -> None:
    vic = _volunteer(ctx_factory, "Vic", "vic@example.org", "2027-06-01T00:00:00Z")
    _volunteer(ctx_factory, "Idle Ida", "ida@example.org", "2027-06-01T00:00:00Z")
    entry = volunteers.assign(
        ctx_factory("operator"),
        {
            "volunteer_id": str(vic["id"]),
            "duty": "scorekeeper",
            "starts_at": "2027-01-11T09:00:00Z",
            "ends_at": "2027-01-11T13:00:00Z",
        },
    )
    volunteers.complete(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "actual_minutes": "250", "at": "2027-01-11T13:00:00Z"},
    )
    hours = volunteers.hours(ctx_factory("manager"), dict(WINDOW))
    assert hours == {
        "completed": 1,
        "no_shows": 0,
        "actual_minutes": 250,
        "by_volunteer": {"Vic": {"assignments": 1, "actual_minutes": 250}},
        "by_duty_minutes": {"scorekeeper": 250},
    }
    # A check expiring exactly at the horizon still lists, and
    # one expiring exactly at --at lists with zero days left.
    soon = volunteers.expiring(ctx_factory("manager"), {"at": "2027-05-02T00:00:00Z", "days": "30"})
    assert [row["name"] for row in soon] == ["Idle Ida", "Vic"]
    assert [row["days_left"] for row in soon] == [30, 30]
    at_edge = volunteers.expiring(
        ctx_factory("manager"), {"at": "2027-06-01T00:00:00Z", "days": "0"}
    )
    assert [row["days_left"] for row in at_edge] == [0, 0]
    assert (
        volunteers.expiring(ctx_factory("manager"), {"at": "2027-06-02T00:00:00Z", "days": "30"})
        == []
    )


def _meter(ctx: Ctx, code: str, kind: str, unit: str) -> Record:
    return utilities.add_meter(
        ctx("manager"),
        {
            "code": code,
            "kind": kind,
            "unit": unit,
            "multiplier": "10",
            "milli_cents_per_unit": "26100",
            "initial_reading": "1000",
            "installed_at": "2026-12-15T00:00:00Z",
        },
    )


def _reading(ctx: Ctx, meter: Record, at: str, value: str) -> Record:
    return utilities.record(
        ctx("operator"),
        {
            "meter_id": str(meter["id"]),
            "read_at": at,
            "reading_value": value,
            "estimated": "false",
            "reader_name": "Rita Reader",
        },
    )


def test_utilities_latest_and_summary_equivalence(ctx_factory: Ctx) -> None:
    elec = _meter(ctx_factory, "ELEC1", "electricity", "kWh")
    gas = _meter(ctx_factory, "GAS1", "gas", "m3")
    _reading(ctx_factory, elec, "2027-02-01T09:00:00Z", "1100")
    _reading(ctx_factory, elec, "2027-02-15T09:00:00Z", "1150")
    latest = utilities.latest(ctx_factory("viewer"), {})
    assert [(row["code"], row["last_reading"]) for row in latest] == [
        ("ELEC1", 1150),
        ("GAS1", None),
    ]
    assert [row["code"] for row in utilities.latest(ctx_factory("viewer"), {"kind": "gas"})] == [
        "GAS1"
    ]
    summary = utilities.summary(ctx_factory("manager"), dict(WINDOW))
    # 100 then 50 units, multiplier 10, 24500 milli-cents each.
    assert summary["readings"] == 2
    assert summary["by_kind"] == {
        "electricity": {"readings": 2, "consumed_units": 1500, "cost_cents": 39_150}
    }
    assert summary["total_cost_cents"] == 39_150
    assert gas["status"] == "in_service"


def _stream(ctx: Ctx, name: str, kind: str) -> Record:
    return waste.add_stream(
        ctx("manager"),
        {
            "name": name,
            "kind": kind,
            "container_capacity_kg": "640",
            "collection_interval_days": "7",
            "compound_zone": "north_yard",
        },
    )


def _collect(ctx: Ctx, stream: Record, at: str, kg: str, contamination: str = "0") -> Record:
    return waste.collect(
        ctx("operator"),
        {
            "stream_id": str(stream["id"]),
            "collected_at": at,
            "weight_kg": kg,
            "contamination_pct": contamination,
            "cost_cents": "1250",
        },
    )


def test_waste_overdue_diversion_and_summary_equivalence(ctx_factory: Ctx) -> None:
    recycling = _stream(ctx_factory, "Recycling", "recycling")
    general = _stream(ctx_factory, "General", "general")
    _collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "200", "10")
    rejected = _collect(ctx_factory, recycling, "2027-02-08T08:00:00Z", "180", "11")
    assert rejected["status"] == "rejected"
    _collect(ctx_factory, general, "2027-02-03T08:00:00Z", "100")
    # The rejected load is not the latest collection: overdue
    # still counts from the collected load on 2027-02-01.
    overdue = waste.overdue(ctx_factory("viewer"), {"at": "2027-02-10T08:00:00Z"})
    assert [(row["name"], row["days_overdue"]) for row in overdue] == [("Recycling", 2)]
    diversion = waste.diversion(ctx_factory("viewer"), dict(WINDOW))
    assert diversion == {
        "collected_kg": 300,
        "diverted_kg": 200,
        "diversion_basis_points": 6_666,
    }
    summary = waste.summary(ctx_factory("manager"), dict(WINDOW))
    assert summary["collections"] == 3
    assert summary["rejected"] == 1
    assert summary["by_kind"]["recycling"] == {
        "collections": 2,
        "rejected": 1,
        "weight_kg": 200,
        "cost_cents": 2_500,
    }
    assert summary["total_cost_cents"] == 3_750


def _book(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "board_number": "9",
        "sponsor_name": "Northgate Outfitters",
        "contact_email": "boards@northgate.example",
        "position": "centre",
        "starts_at": "2027-01-01T00:00:00Z",
        "ends_at": "2027-03-02T00:00:00Z",
    }
    args.update(overrides)
    return sponsor_boards.book(ctx("manager"), args)


def test_boards_occupancy_expiring_and_summary_equivalence(ctx_factory: Ctx) -> None:
    first = _book(ctx_factory)
    _book(
        ctx_factory,
        board_number="8",
        sponsor_name="Neighbour",
        position="ends",
        starts_at="2027-02-01T00:00:00Z",
        ends_at="2027-04-02T00:00:00Z",
    )
    cancelled = _book(
        ctx_factory,
        board_number="10",
        sponsor_name="Gone",
        starts_at="2027-01-15T00:00:00Z",
        ends_at="2027-03-16T00:00:00Z",
    )
    sponsor_boards.cancel(
        ctx_factory("operator"),
        {"id": str(cancelled["id"]), "cancelled_at": "2027-01-10T00:00:00Z"},
    )
    occupancy = sponsor_boards.occupancy(ctx_factory("viewer"), {"at": "2027-02-15T00:00:00Z"})
    assert occupancy["occupied"] == 2
    assert occupancy["sponsors_by_board"] == {"8": "Neighbour", "9": "Northgate Outfitters"}
    # Ends exactly at the horizon still lists (inclusive).
    expiring = sponsor_boards.expiring(
        ctx_factory("viewer"), {"at": "2027-02-01T00:00:00Z", "days": "29"}
    )
    assert [(row["board_number"], row["days_left"]) for row in expiring] == [(9, 29)]
    summary = sponsor_boards.summary(ctx_factory("manager"), dict(WINDOW))
    assert summary["contracts"] == 2  # the cancelled contract is out
    assert summary["by_position"]["centre"]["total_cents"] == 90_000
    assert summary["booked_cents"] == 90_000 + 50_000
    assert first["status"] in ("reserved", "active")


def test_volunteers_summary_counts_by_status(ctx_factory: Ctx) -> None:
    vic = _volunteer(ctx_factory, "Vic", "vic@example.org", "2027-06-01T00:00:00Z")
    done = volunteers.assign(
        ctx_factory("operator"),
        {
            "volunteer_id": str(vic["id"]),
            "duty": "steward",
            "starts_at": "2027-01-11T09:00:00Z",
            "ends_at": "2027-01-11T13:00:00Z",
        },
    )
    volunteers.complete(
        ctx_factory("operator"),
        {"id": str(done["id"]), "actual_minutes": "240", "at": "2027-01-11T13:00:00Z"},
    )
    volunteers.assign(
        ctx_factory("operator"),
        {
            "volunteer_id": str(vic["id"]),
            "duty": "driver",
            "starts_at": "2027-01-12T09:00:00Z",
            "ends_at": "2027-01-12T11:00:00Z",
        },
    )
    summary = volunteers.summary(ctx_factory("manager"), dict(WINDOW))
    assert summary["assignments"] == 2
    # Only statuses that occurred are reported, as before.
    assert summary["by_status"] == {"completed": 1, "scheduled": 1}
    assert summary["volunteers_active"] == 1
    # Both assignments are live: 240 + 120 scheduled minutes.
    assert summary["scheduled_minutes"] == 360


def test_waste_summary_void_rows_stay_out_of_kind_buckets(ctx_factory: Ctx) -> None:
    recycling = _stream(ctx_factory, "Recycling", "recycling")
    kept = _collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "200", "10")
    voided = _collect(ctx_factory, recycling, "2027-02-02T08:00:00Z", "100", "5")
    waste.void_collection(
        ctx_factory("manager"), {"id": str(voided["id"]), "at": "2027-02-03T08:00:00Z"}
    )
    summary = waste.summary(ctx_factory("manager"), dict(WINDOW))
    assert summary["collections"] == 1
    assert summary["by_kind"]["recycling"]["weight_kg"] == 200
    assert summary["by_kind"]["recycling"]["cost_cents"] == 1_250
    # The headline cost still counts the voided row, as before.
    assert summary["total_cost_cents"] == 2_500
    assert kept["status"] == "collected"
    diversion = waste.diversion(ctx_factory("viewer"), dict(WINDOW))
    assert diversion["collected_kg"] == 200
    assert diversion["diversion_basis_points"] == 10_000


def test_boards_summary_expired_contracts_still_count(ctx_factory: Ctx) -> None:
    entry = _book(ctx_factory)
    # Paying after the start activates; a second contract that
    # has already ended by the window still counts in it.
    sponsor_boards.pay(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "amount_cents": "90000", "at": "2027-01-05T00:00:00Z"},
    )
    summary = sponsor_boards.summary(ctx_factory("manager"), dict(WINDOW))
    assert summary["contracts"] == 1
    assert summary["by_position"] == {
        "centre": {"contracts": 1, "total_cents": 90_000, "paid_cents": 90_000}
    }
    assert summary["collected_cents"] == 90_000
    occupancy = sponsor_boards.occupancy(ctx_factory("viewer"), {"at": "2027-03-02T00:00:00Z"})
    assert occupancy["occupied"] == 0  # ends exactly at the instant
    occupancy = sponsor_boards.occupancy(ctx_factory("viewer"), {"at": "2027-01-01T00:00:00Z"})
    assert occupancy["occupied"] == 1  # starts exactly at the instant


def test_utilities_summary_void_readings_stay_out(ctx_factory: Ctx) -> None:
    elec = _meter(ctx_factory, "ELEC1", "electricity", "kWh")
    _reading(ctx_factory, elec, "2027-02-01T09:00:00Z", "1100")
    latest = _reading(ctx_factory, elec, "2027-02-15T09:00:00Z", "1150")
    utilities.void_reading(
        ctx_factory("manager"), {"id": str(latest["id"]), "at": "2027-02-16T09:00:00Z"}
    )
    summary = utilities.summary(ctx_factory("manager"), dict(WINDOW))
    assert summary["readings"] == 1
    assert summary["by_kind"]["electricity"]["consumed_units"] == 1_000
    rows = utilities.latest(ctx_factory("viewer"), {"kind": "electricity"})
    # A voided reading stays out of the latest row too: it is
    # neither the baseline nor the displayed last reading.
    assert rows[0]["last_reading"] == 1100


def test_volunteers_hours_minimal_duty_still_listed(ctx_factory: Ctx) -> None:
    vic = _volunteer(ctx_factory, "Vic", "vic@example.org", "2027-06-01T00:00:00Z")
    assignment = volunteers.assign(
        ctx_factory("operator"),
        {
            "volunteer_id": str(vic["id"]),
            "duty": "driver",
            "starts_at": "2027-01-11T09:00:00Z",
            "ends_at": "2027-01-11T10:00:00Z",
        },
    )
    volunteers.complete(
        ctx_factory("operator"),
        {"id": str(assignment["id"]), "actual_minutes": "1", "at": "2027-01-11T10:00:00Z"},
    )
    hours = volunteers.hours(ctx_factory("manager"), dict(WINDOW))
    # A duty with completed work lists even at one minute,
    # and the volunteer counts as having completed work.
    assert hours["by_duty_minutes"] == {"driver": 1}
    assert hours["by_volunteer"] == {"Vic": {"assignments": 1, "actual_minutes": 1}}
    assert hours["completed"] == 1


def test_boards_expiring_horizon_is_inclusive(ctx_factory: Ctx) -> None:
    _book(ctx_factory)
    # Contract ends 2027-03-02; a 30-day horizon from 2027-01-31
    # lands exactly on the end and still lists it.
    rows = sponsor_boards.expiring(
        ctx_factory("viewer"), {"at": "2027-01-31T00:00:00Z", "days": "30"}
    )
    assert len(rows) == 1
    assert rows[0]["days_left"] == 30
    rows = sponsor_boards.expiring(
        ctx_factory("viewer"), {"at": "2027-01-30T00:00:00Z", "days": "30"}
    )
    assert rows == []


def test_utilities_latest_ignores_other_kinds(ctx_factory: Ctx) -> None:
    elec = _meter(ctx_factory, "ELEC9", "electricity", "kWh")
    water = _meter(ctx_factory, "WATR9", "water", "m3")
    _reading(ctx_factory, elec, "2027-02-01T09:00:00Z", "1100")
    _reading(ctx_factory, water, "2027-02-02T09:00:00Z", "1050")
    rows = utilities.latest(ctx_factory("viewer"), {"kind": "water"})
    assert [row["code"] for row in rows] == ["WATR9"]
    assert rows[0]["last_reading"] == 1050
    summary = utilities.summary(ctx_factory("manager"), dict(WINDOW))
    assert set(summary["by_kind"]) == {"electricity", "water"}


def test_waste_overdue_rejected_load_does_not_reset_clock(ctx_factory: Ctx) -> None:
    recycling = _stream(ctx_factory, "Recycling", "recycling")
    _collect(ctx_factory, recycling, "2027-01-05T08:00:00Z", "200", "10")
    rejected = _collect(ctx_factory, recycling, "2027-02-01T08:00:00Z", "50", "40")
    assert rejected["status"] == "rejected"
    rows = waste.overdue(ctx_factory("viewer"), {"at": "2027-02-10T08:00:00Z"})
    # Interval is 7 days from the last collected load, so the
    # stream is long overdue despite the rejected February load.
    assert [row["name"] for row in rows] == ["Recycling"]


def test_volunteers_expiring_already_expired_excluded(ctx_factory: Ctx) -> None:
    _volunteer(ctx_factory, "Lapsed Lou", "lou@example.org", "2027-01-01T00:00:00Z")
    _volunteer(ctx_factory, "Current Cyd", "cyd@example.org", "2027-01-20T00:00:00Z")
    rows = volunteers.expiring(ctx_factory("manager"), {"at": "2027-01-10T00:00:00Z", "days": "30"})
    assert [row["name"] for row in rows] == ["Current Cyd"]
    assert rows[0]["days_left"] == 10
