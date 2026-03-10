"""Triathlon services: waves, split order, finish totals, results."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import triathlon_club as tri
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
START = "2027-06-01T07:00:00Z"
JUN = datetime(2027, 6, 1, tzinfo=UTC)
JUL = datetime(2027, 7, 1, tzinfo=UTC)


def make_race(store: Store, capacity: int = 2) -> int:
    race = tri.add_race(store, "TRI-1", "Lake Olympic", "olympic", START, capacity, 150)
    return int(race["id"])


def enter(store: Store, race_id: int, name: str, birth: int, swim: int) -> int:
    entry = tri.enter_race(store, race_id, name, birth, swim)
    return int(entry["id"])


def race_all_legs(store: Store, entry_id: int, splits: tuple[int, int, int, int, int]) -> None:
    legs = ("swim", "t1", "bike", "t2", "run")
    for leg, seconds in zip(legs, splits, strict=True):
        tri.record_split(store, entry_id, leg, seconds, "2027-06-01T09:00:00Z")


def test_race_derives_metres_and_wetsuit(store: Store) -> None:
    race = tri.add_race(store, "TRI-1", "Lake Olympic", "olympic", START, 2, 150)
    assert (race["swim_m"], race["bike_m"], race["run_m"]) == (1_500, 40_000, 10_000)
    assert race["wetsuit"] == "mandatory"
    with pytest.raises(ValidationError, match="distance_class"):
        tri.add_race(store, "TRI-2", "Ultra", "ultra", START, 2, 150)


def test_entry_derives_wave_group_fee_and_capacity(store: Store) -> None:
    race_id = make_race(store, capacity=2)
    sam = tri.enter_race(store, race_id, "Sam", 1995, 1_350)
    assert sam["wave"] == 1
    assert sam["age_group"] == "senior"
    assert sam["fee_cents"] == 7_500
    assert sam["wave_places_left"] == 1
    jo = tri.enter_race(store, race_id, "Jo", 2010, 1_400)
    assert jo["age_group"] == "junior"
    assert jo["fee_cents"] == 3_750
    assert jo["wave_places_left"] == 0
    with pytest.raises(ConflictError, match="wave 1 of TRI-1 is full"):
        tri.enter_race(store, race_id, "Kim", 1990, 1_450)
    kim = tri.enter_race(store, race_id, "Kim", 1990, 2_400)
    assert kim["wave"] == 7
    with pytest.raises(ConflictError, match="already entered"):
        tri.enter_race(store, race_id, "Sam", 1995, 2_400)


def test_withdrawal_refund_and_state(store: Store) -> None:
    race_id = make_race(store)
    entry_id = enter(store, race_id, "Sam", 1995, 1_350)
    withdrawn = tri.withdraw_entry(store, entry_id, "2027-04-01T07:00:00Z")
    assert withdrawn["refund_cents"] == 6_750
    assert withdrawn["status"] == "withdrawn"
    with pytest.raises(ConflictError, match="is withdrawn"):
        tri.withdraw_entry(store, entry_id, "2027-04-02T07:00:00Z")
    # A withdrawn athlete may enter again; the old row stays history.
    again = tri.enter_race(store, race_id, "Sam", 1995, 1_350)
    assert again["status"] == "entered"


def test_split_order_pace_and_duplicates(store: Store) -> None:
    race_id = make_race(store)
    entry_id = enter(store, race_id, "Sam", 1995, 1_350)
    with pytest.raises(ConflictError, match="before its earlier legs"):
        tri.record_split(store, entry_id, "bike", 3_600, "2027-06-01T08:00:00Z")
    with pytest.raises(ValidationError, match="not believable"):
        tri.record_split(store, entry_id, "swim", 600, "2027-06-01T07:20:00Z")
    swim = tri.record_split(store, entry_id, "swim", 1_350, "2027-06-01T07:23:00Z")
    assert swim["pace_seconds_per_km"] == 900
    with pytest.raises(ConflictError, match="already recorded"):
        tri.record_split(store, entry_id, "swim", 1_400, "2027-06-01T07:24:00Z")


def test_finish_total_includes_standing_penalties_only(store: Store) -> None:
    race_id = make_race(store)
    entry_id = enter(store, race_id, "Sam", 1995, 1_350)
    with pytest.raises(ConflictError, match="0 of 5 legs"):
        tri.finish_entry(store, entry_id)
    race_all_legs(store, entry_id, (1_350, 60, 3_600, 45, 2_400))
    drafting = tri.issue_penalty(
        store, entry_id, "drafting", "Official Rue", "2027-06-01T08:30:00Z"
    )
    assert drafting["seconds"] == 300
    store.transition("triathlon_penalties", int(drafting["id"]), "served")
    littering = tri.issue_penalty(
        store, entry_id, "littering", "Official Rue", "2027-06-01T08:40:00Z"
    )
    store.transition("triathlon_penalties", int(littering["id"]), "overturned")
    finished = tri.finish_entry(store, entry_id)
    assert finished["split_seconds"] == 7_455
    assert finished["penalty_seconds"] == 300
    assert finished["total_seconds"] == 7_755
    with pytest.raises(ConflictError, match="is finished"):
        tri.finish_entry(store, entry_id)


def test_results_places_and_age_group_ranks(store: Store) -> None:
    race_id = make_race(store, capacity=5)
    sam = enter(store, race_id, "Sam", 1995, 1_350)
    kim = enter(store, race_id, "Kim", 1990, 2_400)
    jo = enter(store, race_id, "Jo", 2010, 1_800)
    race_all_legs(store, sam, (1_350, 60, 3_600, 45, 2_400))
    race_all_legs(store, kim, (2_400, 90, 4_200, 60, 3_000))
    race_all_legs(store, jo, (1_800, 75, 3_900, 50, 2_700))
    for entry_id in (kim, jo, sam):
        tri.finish_entry(store, entry_id)
    results = tri.race_results(store, race_id)
    assert [row["athlete_name"] for row in results] == ["Sam", "Jo", "Kim"]
    assert [row["place"] for row in results] == [1, 2, 3]
    assert results[0]["age_group_place"] == 1
    assert results[1]["age_group_place"] == 1
    assert results[2]["age_group_place"] == 2
    assert results[1]["total_seconds"] == 8_525


def test_position_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    race_id = make_race(store, capacity=5)
    sam = enter(store, race_id, "Sam", 1995, 1_350)
    enter(store, race_id, "Jo", 2010, 1_800)
    race_all_legs(store, sam, (1_350, 60, 3_600, 45, 2_400))
    tri.finish_entry(store, sam)
    position = tri.race_position(store, race_id)
    assert position["wetsuit"] == "mandatory"
    assert position["entered"] == 1
    assert position["finished"] == 1
    assert position["fees_cents"] == 7_500 + 3_750
    assert position["entries_by_age_group"] == {
        "junior": 1,
        "senior": 1,
        "veteran": 0,
    }
    summary = tri.triathlon_summary(store, JUN, JUL)
    assert summary["races_by_class"]["olympic"] == 1
    assert summary["races"] == 1
    assert summary["finishers"] == 1
    assert summary["splits_recorded"] == 5
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "triathlon entries")
    require_permission(ctx_factory("operator").actor, "triathlon enter")
    require_permission(ctx_factory("viewer").actor, "triathlon quote")


def test_entry_position_splits_penalties_and_clock(store: Store) -> None:
    race_id = make_race(store)
    entry_id = enter(store, race_id, "Sam", 1995, 1_350)
    tri.record_split(store, entry_id, "swim", 1_350, "2027-06-01T07:23:00Z")
    tri.record_split(store, entry_id, "t1", 60, "2027-06-01T07:24:00Z")
    tri.issue_penalty(store, entry_id, "drafting", "Official Rue", "2027-06-01T08:30:00Z")
    position = tri.entry_position(store, entry_id)
    assert position["legs_recorded"] == 2
    assert position["splits"] == {"swim": 1_350, "t1": 60}
    assert position["penalty_seconds"] == 300
    assert position["finish_clock"] is None
    for leg, seconds in (("bike", 3_600), ("t2", 45), ("run", 2_400)):
        tri.record_split(store, entry_id, leg, seconds, "2027-06-01T09:00:00Z")
    tri.finish_entry(store, entry_id)
    done = tri.entry_position(store, entry_id)
    assert done["legs_recorded"] == 5
    assert done["finish_clock"] == "2:09:15"


def test_cli_surface(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = tri.catalogue(ctx_factory("viewer"), {})
    assert "olympic" in catalogue["distance_classes"]
    quote = tri.quote(
        ctx_factory("viewer"),
        {"distance_class": "sprint", "birth_year": "2010", "race_year": "2027"},
    )
    assert quote["fee_cents"] == 2_250
    race = tri.race_add(
        operator,
        {
            "code": "TRI-CLI",
            "name": "CLI Sprint",
            "distance_class": "sprint",
            "starts_at": START,
            "wave_capacity": "10",
            "water_temp_tenths_c": "200",
        },
    )
    assert race["wetsuit"] == "optional"
    entry = tri.enter(
        operator,
        {
            "race_id": str(race["id"]),
            "athlete_name": "Sam",
            "birth_year": "1995",
            "predicted_swim_seconds": "700",
        },
    )
    assert entry["fee_cents"] == 4_500
    entries = tri.list_entries(manager, {"race_id": str(race["id"])})
    assert [row["athlete_name"] for row in entries] == ["Sam"]
    position = tri.position(manager, {"id": str(race["id"])})
    assert position["entered"] == 1


def test_cli_race_lifecycle_penalty_and_dnf(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    race = tri.race_add(
        operator,
        {
            "code": "TRI-LIFE",
            "name": "Lifecycle Olympic",
            "distance_class": "olympic",
            "starts_at": START,
            "wave_capacity": "10",
            "water_temp_tenths_c": "200",
        },
    )
    race_id = str(race["id"])
    assert tri.race_open(operator, {"id": race_id})["status"] == "open"
    entry = tri.enter(
        operator,
        {
            "race_id": race_id,
            "athlete_name": "Sam",
            "birth_year": "1995",
            "predicted_swim_seconds": "1350",
        },
    )
    entry_id = str(entry["id"])
    split = tri.split(
        operator,
        {
            "entry_id": entry_id,
            "leg": "swim",
            "seconds": "1350",
            "recorded_at": "2027-06-01T07:23:00Z",
        },
    )
    assert split["pace_seconds_per_km"] == 900
    penalty = tri.penalty(
        operator,
        {
            "entry_id": entry_id,
            "kind": "mount_line",
            "official_name": "Official Rue",
            "issued_at": "2027-06-01T07:25:00Z",
        },
    )
    assert penalty["seconds"] == 30
    served = tri.penalty_serve(operator, {"id": str(penalty["id"])})
    assert served["status"] == "served"
    assert tri.dnf(operator, {"id": entry_id})["status"] == "dnf"
    assert tri.race_close(operator, {"id": race_id})["status"] == "closed"
    assert tri.race_complete(operator, {"id": race_id})["status"] == "completed"
    races = tri.list_races(manager, {"distance_class": "olympic"})
    assert [row["code"] for row in races] == ["TRI-LIFE"]
    summary = tri.summary(manager, {"from": "2027-06-01T00:00:00Z", "to": "2027-07-01T00:00:00Z"})
    assert summary["penalties_issued"] == 1
    assert summary["penalty_seconds"] == 30


def test_entry_into_closed_race_and_penalty_guards(store: Store) -> None:
    race_id = make_race(store)
    entry_id = enter(store, race_id, "Sam", 1995, 1_350)
    store.transition("triathlon_races", race_id, "open")
    store.transition("triathlon_races", race_id, "closed")
    with pytest.raises(ConflictError, match="is closed"):
        tri.enter_race(store, race_id, "Jo", 1990, 1_800)
    withdrawn = tri.withdraw_entry(store, entry_id, "2027-05-01T07:00:00Z")
    assert withdrawn["status"] == "withdrawn"
    with pytest.raises(ConflictError, match="is withdrawn"):
        tri.issue_penalty(store, entry_id, "drafting", "Official Rue", "2027-06-01T08:00:00Z")
    with pytest.raises(ConflictError, match="is withdrawn"):
        tri.record_split(store, entry_id, "swim", 1_350, "2027-06-01T07:23:00Z")


def test_results_empty_before_any_finish(store: Store) -> None:
    race_id = make_race(store)
    enter(store, race_id, "Sam", 1995, 1_350)
    assert tri.race_results(store, race_id) == []
    position = tri.race_position(store, race_id)
    assert position["finished"] == 0
    assert position["refunds_cents"] == 0
