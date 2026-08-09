"""Angling club: permit fees, pegs, bag limits, weigh-in ranking."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import angling_club as angling
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _water(store: Store, pegs: int = 10) -> Record:
    return store.create(
        "angling_waters",
        {"code": "LAKE-1", "name": "Mill Lake", "kind": "lake", "pegs_count": pegs},
    )


def _member(store: Store, name: str, email: str, category: str = "adult") -> Record:
    return store.create(
        "angling_members",
        {
            "name": name,
            "email": email,
            "category": category,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def _match(store: Store, water_id: int) -> Record:
    return angling.schedule_match(
        store,
        water_id,
        "Winter league round 1",
        "2027-01-10T09:00:00Z",
        "2027-01-10T15:00:00Z",
        1_000,
    )


def test_points_specimens_and_permit_fees_exact() -> None:
    assert angling.catch_points("carp", 9_000) == 90
    assert angling.catch_points("roach", 900) == 22
    assert angling.catch_points("eel", 1_500) == 45
    assert angling.is_specimen("carp", 9_000) is True
    assert angling.is_specimen("carp", 8_999) is False
    assert angling.permit_days("2027-01-01T09:00:00Z", "2027-01-03T09:00:00Z") == 2
    assert angling.permit_days("2027-01-01T09:00:00Z", "2027-01-01T17:00:00Z") == 1
    assert (
        angling.permit_fee_cents("adult", "2027-01-01T09:00:00Z", "2027-01-08T09:00:00Z") == 5_600
    )
    assert (
        angling.permit_fee_cents("junior", "2027-01-01T09:00:00Z", "2027-07-01T09:00:00Z") == 4_500
    )
    assert angling.water_chemistry_ok(50, 65) is True
    assert angling.water_chemistry_ok(49, 70) is False
    assert angling.water_chemistry_ok(80, 86) is False
    assert angling.average_fish_grams(50_000, 200) == 250
    quote = angling.quote_angling(
        "concession", "2027-01-01T09:00:00Z", "2027-01-11T09:00:00Z", "pike"
    )
    assert quote == {
        "permit_days": 10,
        "permit_fee_cents": 5_000,
        "specimen_grams": 7_000,
        "points_for_specimen": 105,
    }
    with pytest.raises(ValidationError, match="species must"):
        angling.catch_points("shark", 1_000)


def test_permits_overlap_and_expire(store: Store) -> None:
    water = _water(store)
    member = _member(store, "Angler Ann", "ann@example.org")
    permit = angling.issue_permit(
        store,
        int(member["id"]),
        int(water["id"]),
        "2027-01-01T09:00:00Z",
        "2027-01-08T09:00:00Z",
    )
    assert permit["fee_cents"] == 5_600
    with pytest.raises(ConflictError, match="already holds permit"):
        angling.issue_permit(
            store,
            int(member["id"]),
            int(water["id"]),
            "2027-01-05T09:00:00Z",
            "2027-01-12T09:00:00Z",
        )
    expiring = angling.permits_expiring(store, JAN, 90)
    assert [row["id"] for row in expiring] == [permit["id"]]
    assert expiring[0]["member_name"] == "Angler Ann"
    expired = angling.expire_permits(store, datetime(2027, 1, 9, tzinfo=UTC))
    assert [row["id"] for row in expired] == [permit["id"]]
    assert expired[0]["status"] == "expired"
    renewed = angling.issue_permit(
        store,
        int(member["id"]),
        int(water["id"]),
        "2027-01-09T09:00:00Z",
        "2027-01-16T09:00:00Z",
    )
    revoked = angling.revoke_permit(store, int(renewed["id"]))
    assert revoked["status"] == "revoked"


def test_match_weigh_in_and_standings(store: Store) -> None:
    water = _water(store)
    ann = _member(store, "Angler Ann", "ann@example.org")
    bob = _member(store, "Angler Bob", "bob@example.org")
    match = _match(store, int(water["id"]))
    ann_entry = angling.enter_match(store, int(match["id"]), int(ann["id"]), 3)
    bob_entry = angling.enter_match(store, int(match["id"]), int(bob["id"]), 5)
    cat = _member(store, "Angler Cat", "cat@example.org")
    with pytest.raises(ConflictError, match="peg 3 is already drawn"):
        angling.enter_match(store, int(match["id"]), int(cat["id"]), 3)
    with pytest.raises(ValidationError, match="exceeds the water"):
        angling.enter_match(store, int(match["id"]), int(cat["id"]), 11)
    angling.check_in_entry(store, int(ann_entry["id"]))
    angling.check_in_entry(store, int(bob_entry["id"]))
    started = angling.start_match(store, int(match["id"]))
    assert started["anglers"] == 2
    carp = angling.record_catch(
        store, int(ann_entry["id"]), "carp", 9_500, 700, "2027-01-10T10:00:00Z", True
    )
    assert (carp["points"], carp["specimen"], carp["keepnet_grams"]) == (95, True, 9_500)
    angling.record_catch(
        store, int(ann_entry["id"]), "roach", 800, 300, "2027-01-10T11:00:00Z", True
    )
    angling.record_catch(
        store, int(bob_entry["id"]), "pike", 7_200, 900, "2027-01-10T10:30:00Z", True
    )
    angling.record_catch(
        store, int(bob_entry["id"]), "bream", 2_000, 450, "2027-01-10T12:00:00Z", True
    )
    with pytest.raises(ValidationError, match="outside the match window"):
        angling.record_catch(
            store, int(bob_entry["id"]), "perch", 500, 250, "2027-01-10T16:00:00Z", True
        )
    with pytest.raises(ValidationError, match="before its ends_at"):
        angling.complete_match(store, int(match["id"]), datetime(2027, 1, 10, 14, tzinfo=UTC))
    table = angling.match_standings(store, int(match["id"]))
    assert [(row["member_name"], row["weight_grams"], row["rank"]) for row in table] == [
        ("Angler Ann", 10_300, 1),
        ("Angler Bob", 9_200, 2),
    ]
    assert table[0]["specimens"] == 1
    assert table[1]["biggest_grams"] == 7_200
    completed = angling.complete_match(
        store, int(match["id"]), datetime(2027, 1, 10, 15, tzinfo=UTC)
    )
    assert completed["status"] == "completed"
    position = angling.member_position(store, int(ann["id"]))
    assert position["fish_caught"] == 2
    assert position["weight_grams"] == 10_300
    assert position["specimens"] == 1


def test_bag_and_keepnet_limits(store: Store) -> None:
    water = _water(store)
    ann = _member(store, "Angler Ann", "ann@example.org")
    bob = _member(store, "Angler Bob", "bob@example.org")
    match = _match(store, int(water["id"]))
    entry = angling.enter_match(store, int(match["id"]), int(ann["id"]), 1)
    other = angling.enter_match(store, int(match["id"]), int(bob["id"]), 2)
    angling.check_in_entry(store, int(entry["id"]))
    angling.check_in_entry(store, int(other["id"]))
    angling.start_match(store, int(match["id"]))
    for hour in (10, 11):
        angling.record_catch(
            store,
            int(entry["id"]),
            "pike",
            3_000,
            700,
            f"2027-01-10T{hour}:00:00Z",
            True,
        )
    with pytest.raises(ConflictError, match="bag limit for pike is 2"):
        angling.record_catch(
            store, int(entry["id"]), "pike", 3_000, 700, "2027-01-10T12:00:00Z", True
        )
    angling.record_catch(store, int(entry["id"]), "carp", 19_000, 900, "2027-01-10T12:30:00Z", True)
    with pytest.raises(ConflictError, match="keepnet limit"):
        angling.record_catch(
            store, int(entry["id"]), "carp", 1_000, 400, "2027-01-10T13:00:00Z", True
        )


def test_stocking_and_water_inspection(store: Store) -> None:
    water = _water(store)
    stocked = angling.stock_water(
        store,
        int(water["id"]),
        "carp",
        200,
        50_000,
        "Fish Farm Fay",
        "2027-01-05T09:00:00Z",
        40_000,
    )
    assert stocked["average_fish_grams"] == 250
    failed = angling.inspect_water(
        store, int(water["id"]), "2027-01-06T09:00:00Z", "Checker Cal", 40, 70
    )
    assert (failed["passed"], failed["water_status"]) == (0, "closed")
    passed = angling.inspect_water(
        store, int(water["id"]), "2027-01-07T09:00:00Z", "Checker Cal", 80, 72
    )
    assert (passed["passed"], passed["water_status"]) == (1, "available")
    position = angling.water_position(store, int(water["id"]))
    assert position["stocked_fish"] == 200
    assert position["stocked_grams"] == 50_000
    assert position["last_oxygen_x10"] == 80


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    water = _water(store)
    match = _match(store, int(water["id"]))
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "angling catalogue")
    require_permission(viewer, "angling quote")
    require_permission(operator, "angling catch")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "angling catch")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "angling members")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "angling permit-revoke")
    require_permission(ctx_factory("manager").actor, "angling standings")
    summary = angling.angling_summary(store, JAN, MAR)
    assert summary["waters_by_kind"]["lake"] == 1
    assert summary["matches"] == 1
    due = angling.matches_due(store, JAN, 90)
    assert [row["id"] for row in due] == [match["id"]]
    assert due[0]["water_code"] == "LAKE-1"
    quote = angling.angling_quote(
        ctx_factory("viewer"),
        {
            "category": "adult",
            "starts_at": "2027-01-01T09:00:00Z",
            "ends_at": "2027-01-08T09:00:00Z",
            "species": "carp",
        },
    )
    assert quote["permit_fee_cents"] == 5_600
    waters = angling.angling_waters(ctx_factory("manager"), {"kind": "lake"})
    assert len(waters) == 1


def test_due_reports_batch_lookups_and_empty(store: Store) -> None:
    assert angling.matches_due(store, JAN, 90) == []
    assert angling.permits_expiring(store, JAN, 90) == []
    water = _water(store)
    ann = _member(store, "Angler Ann", "ann@example.org")
    bob = _member(store, "Angler Bob", "bob@example.org")
    cat = _member(store, "Angler Cat", "cat@example.org")
    first = _match(store, int(water["id"]))
    second = angling.schedule_match(
        store,
        int(water["id"]),
        "Winter league round 2",
        "2027-01-17T09:00:00Z",
        "2027-01-17T15:00:00Z",
        1_000,
    )
    angling.enter_match(store, int(first["id"]), int(ann["id"]), 3)
    bob_entry = angling.enter_match(store, int(first["id"]), int(bob["id"]), 5)
    angling.check_in_entry(store, int(bob_entry["id"]))
    angling.enter_match(store, int(second["id"]), int(cat["id"]), 7)
    due = angling.matches_due(store, JAN, 90)
    assert [(row["id"], row["water_code"], row["entries"]) for row in due] == [
        (first["id"], "LAKE-1", 2),
        (second["id"], "LAKE-1", 1),
    ]
    for member in (ann, bob):
        angling.issue_permit(
            store,
            int(member["id"]),
            int(water["id"]),
            "2027-01-01T09:00:00Z",
            "2027-01-08T09:00:00Z",
        )
    expiring = angling.permits_expiring(store, JAN, 90)
    assert [(row["member_name"], row["water_code"]) for row in expiring] == [
        ("Angler Ann", "LAKE-1"),
        ("Angler Bob", "LAKE-1"),
    ]
