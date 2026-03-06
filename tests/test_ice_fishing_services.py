"""Ice fishing services: holes cap entries, weigh-in, board."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import ice_fishing as ice
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
START = "2027-01-10T08:00:00Z"
END = "2027-01-10T16:00:00Z"
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def make_derby(store: Store, holes: int = 3, thickness: int = 220) -> int:
    derby = ice.add_derby(store, "DERBY-1", "Lake Derby", START, END, thickness)
    derby_id = int(derby["id"])
    zones = ("north", "south", "east", "west")
    for number in range(1, holes + 1):
        ice.drill_hole(store, derby_id, number, zones[number % len(zones)])
    return derby_id


def seat(store: Store, derby_id: int, name: str, category: str, hole: int) -> int:
    entry = ice.enter_derby(store, derby_id, name, category)
    entry_id = int(entry["id"])
    hole_row = store.find("ice_fishing_holes", derby_id=derby_id, hole_number=hole)
    assert hole_row is not None
    ice.assign_hole(store, entry_id, int(hole_row["id"]))
    return entry_id


def test_derby_refuses_thin_ice_and_backwards_window(store: Store) -> None:
    with pytest.raises(ValidationError, match="under 100 mm"):
        ice.add_derby(store, "D-1", "Thin", START, END, 90)
    with pytest.raises(ValidationError, match="after starts_at"):
        ice.add_derby(store, "D-2", "Backwards", END, START, 220)
    derby = ice.add_derby(store, "D-3", "Lake Derby", START, END, 220)
    assert derby["ice_verdict"] == "crowd"


def test_holes_cap_the_field_and_seating_rules(store: Store) -> None:
    derby_id = make_derby(store, holes=3)
    sam = seat(store, derby_id, "Sam", "adult", 1)
    seat(store, derby_id, "Jo", "junior", 2)
    kim = ice.enter_derby(store, derby_id, "Kim", "family")
    assert kim["fee_cents"] == 4_000
    assert kim["holes_left"] == 0
    with pytest.raises(ConflictError, match="3 holes and 3 anglers"):
        ice.enter_derby(store, derby_id, "Pat", "adult")
    with pytest.raises(ConflictError, match="already entered"):
        ice.enter_derby(store, derby_id, "Sam", "adult")
    hole_two = store.find("ice_fishing_holes", derby_id=derby_id, hole_number=2)
    assert hole_two is not None
    with pytest.raises(ConflictError, match="already holds a hole"):
        ice.assign_hole(store, sam, int(hole_two["id"]))
    with pytest.raises(ConflictError, match="is occupied"):
        ice.assign_hole(store, int(kim["id"]), int(hole_two["id"]))


def test_checkin_needs_hole_and_open_derby(store: Store) -> None:
    derby_id = make_derby(store, holes=2)
    entry = ice.enter_derby(store, derby_id, "Sam", "adult")
    entry_id = int(entry["id"])
    with pytest.raises(ConflictError, match="holds no hole"):
        ice.check_in(store, entry_id, START)
    hole = store.find("ice_fishing_holes", derby_id=derby_id, hole_number=1)
    assert hole is not None
    ice.assign_hole(store, entry_id, int(hole["id"]))
    with pytest.raises(ConflictError, match="is planned"):
        ice.check_in(store, entry_id, START)
    store.transition("ice_fishing_derbies", derby_id, "open")
    checked = ice.check_in(store, entry_id, "2027-01-10T08:30:00Z")
    assert checked["status"] == "checked_in"


def test_weigh_in_window_verifier_and_bag_limit(store: Store) -> None:
    derby_id = make_derby(store, holes=2)
    sam = seat(store, derby_id, "Sam", "adult", 1)
    jo = seat(store, derby_id, "Jo", "junior", 2)
    store.transition("ice_fishing_derbies", derby_id, "open")
    ice.check_in(store, sam, START)
    ice.check_in(store, jo, START)
    with pytest.raises(ValidationError, match="outside the derby window"):
        ice.record_catch(store, sam, "perch", 500, 200, "2027-01-10T07:00:00Z")
    with pytest.raises(ValidationError, match="goes back"):
        ice.record_catch(store, sam, "pike", 100, 400, "2027-01-10T09:00:00Z")
    with pytest.raises(ValidationError, match="named verifier"):
        ice.record_catch(store, sam, "pike", 7_000, 800, "2027-01-10T09:00:00Z")
    heavy = ice.record_catch(store, sam, "pike", 7_000, 800, "2027-01-10T09:00:00Z", "Official Rue")
    assert heavy["points"] == 7_800
    for index in range(10):
        ice.record_catch(store, jo, "perch", 200 + index, 180, "2027-01-10T10:00:00Z")
    with pytest.raises(ConflictError, match="bag limit for perch is 10"):
        ice.record_catch(store, jo, "perch", 300, 190, "2027-01-10T11:00:00Z")


def test_leaderboard_heaviest_three_and_prize_split(store: Store) -> None:
    derby_id = make_derby(store, holes=3)
    sam = seat(store, derby_id, "Sam", "adult", 1)
    jo = seat(store, derby_id, "Jo", "junior", 2)
    kim = seat(store, derby_id, "Kim", "family", 3)
    store.transition("ice_fishing_derbies", derby_id, "open")
    for entry_id in (sam, jo, kim):
        ice.check_in(store, entry_id, START)
    catches = [
        (sam, "perch", 500, 200, ""),
        (sam, "perch", 600, 210, ""),
        (sam, "pike", 7_000, 800, "Official Rue"),
        (sam, "perch", 100, 160, ""),
        (jo, "perch", 300, 180, ""),
    ]
    for entry_id, species, grams, length, verifier in catches:
        row = ice.record_catch(
            store,
            entry_id,
            species,
            grams,
            length,
            "2027-01-10T10:00:00Z",
            verifier,
        )
        ice.verify_catch(store, int(row["id"]))
    # Kim's unverified trout never reaches the board.
    trout = ice.record_catch(store, kim, "trout", 1_000, 300, "2027-01-10T11:00:00Z")
    board = ice.leaderboard(store, derby_id)
    assert [row["angler_name"] for row in board] == ["Sam", "Jo"]
    assert board[0]["points"] == 9_310
    assert board[0]["grams"] == 8_100
    assert board[0]["fish_counted"] == 3
    assert board[0]["prize_cents"] == 3_650
    assert board[1]["points"] == 480
    assert board[1]["prize_cents"] == 2_190
    with pytest.raises(ValidationError, match="before the derby ends"):
        ice.close_derby(store, derby_id, "2027-01-10T15:00:00Z")
    with pytest.raises(ConflictError, match="still await a verdict"):
        ice.close_derby(store, derby_id, "2027-01-10T17:00:00Z")
    store.transition("ice_fishing_catches", int(trout["id"]), "rejected")
    closed = ice.close_derby(store, derby_id, "2027-01-10T17:00:00Z")
    assert closed["status"] == "closed"
    assert closed["board"][0]["angler_name"] == "Sam"


def test_position_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    derby_id = make_derby(store, holes=2)
    sam = seat(store, derby_id, "Sam", "adult", 1)
    seat(store, derby_id, "Jo", "junior", 2)
    store.transition("ice_fishing_derbies", derby_id, "open")
    ice.check_in(store, sam, START)
    row = ice.record_catch(store, sam, "perch", 500, 200, "2027-01-10T10:00:00Z")
    ice.verify_catch(store, int(row["id"]))
    position = ice.derby_position(store, derby_id)
    assert position["holes_drilled"] == 2
    assert position["holes_occupied"] == 2
    assert position["entries_by_category"] == {
        "adult": 1,
        "junior": 1,
        "family": 0,
    }
    assert position["fees_cents"] == 3_300
    assert position["verified_grams"] == 500
    summary = ice.ice_fishing_summary(store, JAN, FEB)
    assert summary["derbies"] == 1
    assert summary["entries"] == 1
    assert summary["catches_by_species"]["perch"] == 1
    assert summary["verified_grams"] == 500
    assert summary["unverified_catches"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "icefishing entries")
    require_permission(ctx_factory("operator").actor, "icefishing enter")
    require_permission(ctx_factory("viewer").actor, "icefishing quote")


def test_hole_map_zones_states_and_verified_share(store: Store) -> None:
    derby_id = make_derby(store, holes=4)
    sam = seat(store, derby_id, "Sam", "adult", 1)
    store.transition("ice_fishing_derbies", derby_id, "open")
    ice.check_in(store, sam, START)
    row = ice.record_catch(store, sam, "perch", 500, 200, "2027-01-10T10:00:00Z")
    ice.verify_catch(store, int(row["id"]))
    ice.record_catch(store, sam, "perch", 300, 180, "2027-01-10T11:00:00Z")
    hole_map = ice.hole_map(store, derby_id)
    assert hole_map["derby_code"] == "DERBY-1"
    assert sum(hole_map["holes_by_zone"].values()) == 4
    assert hole_map["holes_by_status"]["occupied"] == 1
    assert hole_map["holes_by_status"]["available"] == 3
    assert hole_map["verified_share_bp"] == 5_000


def test_cli_surface(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = ice.catalogue(ctx_factory("viewer"), {})
    assert "perch" in catalogue["species"]
    quote = ice.quote(ctx_factory("viewer"), {"adults": "2", "juniors": "1", "families": "0"})
    assert quote["fee_cents"] == 5_800
    derby = ice.derby_add(
        operator,
        {
            "code": "DERBY-CLI",
            "name": "CLI Derby",
            "starts_at": START,
            "ends_at": END,
            "ice_thickness_mm": "220",
        },
    )
    hole = ice.hole_drill(
        operator,
        {"derby_id": str(derby["id"]), "hole_number": "1", "zone": "north"},
    )
    entry = ice.enter(
        operator,
        {"derby_id": str(derby["id"]), "angler_name": "Sam", "category": "adult"},
    )
    assert entry["fee_cents"] == 2_500
    seated = ice.assign(operator, {"id": str(entry["id"]), "hole_id": str(hole["id"])})
    assert seated["hole_id"] == hole["id"]
    derbies = ice.list_derbies(manager, {})
    assert [row["code"] for row in derbies] == ["DERBY-CLI"]
    holes = ice.holes(manager, {"id": str(derby["id"])})
    assert holes["holes_by_zone"]["north"] == 1


def test_cli_derby_lifecycle_weigh_and_board(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    derby = ice.derby_add(
        operator,
        {
            "code": "DERBY-LIFE",
            "name": "Lifecycle Derby",
            "starts_at": START,
            "ends_at": END,
            "ice_thickness_mm": "220",
        },
    )
    derby_id = str(derby["id"])
    hole = ice.hole_drill(operator, {"derby_id": derby_id, "hole_number": "1", "zone": "north"})
    entry = ice.enter(
        operator,
        {"derby_id": derby_id, "angler_name": "Sam", "category": "adult"},
    )
    ice.assign(operator, {"id": str(entry["id"]), "hole_id": str(hole["id"])})
    assert ice.derby_open(operator, {"id": derby_id})["status"] == "open"
    checked = ice.checkin(operator, {"id": str(entry["id"]), "checked_at": START})
    assert checked["status"] == "checked_in"
    catch = ice.weigh(
        operator,
        {
            "entry_id": str(entry["id"]),
            "species": "perch",
            "weight_grams": "500",
            "length_mm": "200",
            "caught_at": "2027-01-10T10:00:00Z",
        },
    )
    assert catch["points"] == 700
    assert ice.verify(operator, {"id": str(catch["id"])})["status"] == "verified"
    board = ice.board(manager, {"id": derby_id})
    assert board[0]["angler_name"] == "Sam"
    assert board[0]["prize_cents"] == 1_250
    closed = ice.derby_close(operator, {"id": derby_id, "closed_at": "2027-01-10T17:00:00Z"})
    assert closed["status"] == "closed"
    entries = ice.list_entries(manager, {"derby_id": derby_id})
    assert [row["angler_name"] for row in entries] == ["Sam"]
    catches = ice.list_catches(manager, {"species": "perch"})
    assert [row["points"] for row in catches] == [700]
    summary = ice.summary(manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"})
    assert summary["verified_grams"] == 500


def test_duplicate_hole_and_cross_derby_assignment(store: Store) -> None:
    derby_id = make_derby(store, holes=2)
    with pytest.raises(ConflictError, match="already drilled"):
        ice.drill_hole(store, derby_id, 1, "west")
    other = ice.add_derby(store, "DERBY-2", "Other Lake", START, END, 220)
    other_hole = ice.drill_hole(store, int(other["id"]), 1, "north")
    entry = ice.enter_derby(store, derby_id, "Sam", "adult")
    with pytest.raises(ValidationError, match="different derby"):
        ice.assign_hole(store, int(entry["id"]), int(other_hole["id"]))


def test_catch_for_unchecked_entry_and_verify_twice(store: Store) -> None:
    derby_id = make_derby(store, holes=1)
    sam = seat(store, derby_id, "Sam", "adult", 1)
    with pytest.raises(ConflictError, match="is entered"):
        ice.record_catch(store, sam, "perch", 500, 200, "2027-01-10T10:00:00Z")
    store.transition("ice_fishing_derbies", derby_id, "open")
    ice.check_in(store, sam, START)
    row = ice.record_catch(store, sam, "perch", 500, 200, "2027-01-10T10:00:00Z")
    ice.verify_catch(store, int(row["id"]))
    with pytest.raises(ConflictError, match="is verified"):
        ice.verify_catch(store, int(row["id"]))
    board = ice.leaderboard(store, derby_id)
    assert board[0]["prize_cents"] == 1_250
