"""Birdwatching services: walks, bookings, sightings, lists."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface
from rinkline import birdwatching_club as birding
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
MAY = datetime(2027, 5, 1, tzinfo=UTC)
JUN = datetime(2027, 6, 1, tzinfo=UTC)
START = "2027-05-10T05:00:00Z"
END = "2027-05-10T08:00:00Z"
SUNRISE = "2027-05-10T05:30:00Z"


def make_site(store: Store, capacity: int = 12) -> int:
    site = birding.add_site(store, "BIRD-1", "Marsh Hide", "wetland", capacity, "TQ1234")
    return int(site["id"])


def make_walk(store: Store, site_id: int, places: int = 2) -> int:
    walk = birding.plan_walk(store, site_id, "Rue Leader", "dawn", START, END, SUNRISE, places, 1)
    return int(walk["id"])


def test_dawn_walk_window_and_leaders(store: Store) -> None:
    site_id = make_site(store)
    walk = birding.plan_walk(store, site_id, "Rue", "dawn", START, END, SUNRISE, 12, 1)
    assert walk["dawn_offset_minutes"] == -30
    assert walk["leaders_needed"] == 1
    with pytest.raises(ValidationError, match="chorus window"):
        birding.plan_walk(
            store,
            site_id,
            "Rue Dawn",
            "dawn",
            "2027-05-11T03:00:00Z",
            "2027-05-11T06:00:00Z",
            "2027-05-11T05:30:00Z",
            6,
            1,
        )
    with pytest.raises(ValidationError, match="need 2 leaders"):
        birding.plan_walk(
            store,
            site_id,
            "Jo Day",
            "day",
            "2027-05-12T10:00:00Z",
            "2027-05-12T12:00:00Z",
            SUNRISE,
            13,
            1,
        )


def test_hide_capacity_for_seated_walks(store: Store) -> None:
    site_id = make_site(store, capacity=8)
    with pytest.raises(ValidationError, match="hide capacity"):
        birding.plan_walk(store, site_id, "Rue Hide", "dawn", START, END, SUNRISE, 12, 1)
    day = birding.plan_walk(
        store,
        site_id,
        "Rue",
        "day",
        "2027-05-10T10:00:00Z",
        "2027-05-10T12:00:00Z",
        SUNRISE,
        12,
        1,
    )
    assert day["status"] == "planned"


def test_booking_capacity_fee_and_duplicate(store: Store) -> None:
    walk_id = make_walk(store, make_site(store), places=2)
    first = birding.book_walk(store, walk_id, "Sam", "member", "2027-05-01T09:00:00Z")
    assert first["fee_cents"] == 1_200
    assert first["places_left"] == 1
    with pytest.raises(ConflictError, match="already booked"):
        birding.book_walk(store, walk_id, "Sam", "member", "2027-05-01T10:00:00Z")
    guest = birding.book_walk(store, walk_id, "Jo", "guest", "2027-05-01T11:00:00Z")
    assert guest["fee_cents"] == 1_800
    assert guest["places_left"] == 0
    with pytest.raises(ConflictError, match="fully booked"):
        birding.book_walk(store, walk_id, "Kit", "junior", "2027-05-01T12:00:00Z")


def test_cancel_booking_refund(store: Store) -> None:
    walk_id = make_walk(store, make_site(store))
    booking = birding.book_walk(store, walk_id, "Sam", "member", "2027-05-01T09:00:00Z")
    cancelled = birding.cancel_booking(store, int(booking["id"]), "2027-05-01T10:00:00Z")
    assert cancelled["refund_cents"] == 1_080
    position = birding.walk_position(store, walk_id)
    assert position["booked"] == 0
    assert position["fees_cents"] == 0


def test_sighting_window_points_and_duplicate(store: Store) -> None:
    walk_id = make_walk(store, make_site(store))
    sighting = birding.record_sighting(
        store, walk_id, "Sam", "bittern", "scarce", 2, "2027-05-10T06:00:00Z"
    )
    assert sighting["points"] == 8
    with pytest.raises(ConflictError, match="already logged bittern"):
        birding.record_sighting(
            store, walk_id, "Sam", "bittern", "scarce", 1, "2027-05-10T06:30:00Z"
        )
    with pytest.raises(ValidationError, match="inside its walk window"):
        birding.record_sighting(store, walk_id, "Jo", "osprey", "rare", 1, "2027-05-10T09:00:00Z")
    other = birding.record_sighting(
        store, walk_id, "Jo", "bittern", "scarce", 1, "2027-05-10T06:45:00Z"
    )
    assert other["status"] == "reported"


def test_life_list_verified_only(store: Store) -> None:
    walk_id = make_walk(store, make_site(store))
    bittern = birding.record_sighting(
        store, walk_id, "Sam", "bittern", "scarce", 2, "2027-05-10T06:00:00Z"
    )
    birding.record_sighting(store, walk_id, "Sam", "mallard", "common", 9, "2027-05-10T06:30:00Z")
    store.transition("birding_sightings", int(bittern["id"]), "verified")
    life = birding.life_list(store, "Sam")
    assert life["species"] == ["bittern"]
    assert life["species_count"] == 1
    assert life["points"] == 8
    assert life["birds_counted"] == 2
    position = birding.walk_position(store, walk_id)
    assert position["species_verified"] == 1
    assert position["sightings_by_rarity"]["common"] == 1


def test_site_position_and_summary(store: Store) -> None:
    site_id = make_site(store)
    walk_id = make_walk(store, site_id, places=6)
    birding.book_walk(store, walk_id, "Sam", "member", "2027-05-01T09:00:00Z")
    sighting = birding.record_sighting(
        store, walk_id, "Sam", "osprey", "rare", 1, "2027-05-10T06:00:00Z"
    )
    store.transition("birding_sightings", int(sighting["id"]), "verified")
    position = birding.site_position(store, site_id)
    assert position["walks_planned"] == 1
    assert position["places_offered"] == 6
    summary = birding.birdwatching_summary(store, MAY, JUN)
    assert summary["sites_by_habitat"]["wetland"] == 1
    assert summary["walks"] == 1
    assert summary["fees_cents"] == 1_200
    assert summary["points"] == 20


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "birdwatching quote")
    require_permission(ctx_factory("operator").actor, "birdwatching sighting")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "birdwatching life-list")
    require_permission(ctx_factory("manager").actor, "birdwatching summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "birdwatching club",
        [
            manager(
                birding.site_add,
                {
                    "code": "BIRD-C",
                    "name": "Cli Marsh",
                    "habitat": "wetland",
                    "hide_capacity": "12",
                    "grid_ref": "TQ1234",
                },
                save="site",
            ),
            operator(
                birding.walk_plan,
                {
                    "site_id": ref("site"),
                    "leader_name": "Rue",
                    "walk_kind": "dawn",
                    "starts_at": START,
                    "ends_at": END,
                    "sunrise_at": SUNRISE,
                    "places": "6",
                    "leaders": "1",
                },
                save="walk",
            ),
            operator(
                birding.book,
                {
                    "walk_id": ref("walk"),
                    "member_name": "Sam",
                    "member_kind": "member",
                    "booked_at": "2027-05-01T09:00:00Z",
                },
                save="booking",
            ),
            operator(birding.checkin, {"id": ref("booking")}, checks=(("status", "checked_in"),)),
            operator(
                birding.sighting,
                {
                    "walk_id": ref("walk"),
                    "observer_name": "Sam",
                    "species": "bittern",
                    "rarity": "scarce",
                    "birds_count": "1",
                    "seen_at": "2027-05-10T06:00:00Z",
                },
                save="sighting",
            ),
            operator(birding.verify, {"id": ref("sighting")}, checks=(("status", "verified"),)),
            manager(
                birding.quote,
                {
                    "walk_kind": "dawn",
                    "member_kind": "member",
                    "magnification": "8",
                    "objective_mm": "42",
                },
                save="quote",
                checks=(("fee_cents", 1200),),
            ),
            manager(
                birding.list_sites,
                {"habitat": "wetland"},
                save="sites",
                checks=(("list:code", ["BIRD-C"]),),
            ),
            manager(
                birding.summary,
                {"from": "2027-05-01T00:00:00Z", "to": "2027-06-01T00:00:00Z"},
                save="summary",
                checks=(("walks", 1),),
            ),
        ],
    )


def test_species_sightings_verified_totals(store: Store) -> None:
    walk_id = make_walk(store, make_site(store))
    first = birding.record_sighting(
        store, walk_id, "Sam", "bittern", "scarce", 2, "2027-05-10T06:00:00Z"
    )
    second = birding.record_sighting(
        store, walk_id, "Jo", "bittern", "scarce", 1, "2027-05-10T06:30:00Z"
    )
    birding.record_sighting(store, walk_id, "Kit", "bittern", "scarce", 5, "2027-05-10T07:00:00Z")
    store.transition("birding_sightings", int(first["id"]), "verified")
    store.transition("birding_sightings", int(second["id"]), "verified")
    species = birding.species_sightings(store, "bittern")
    assert species["verified"] == 2
    assert species["birds_counted"] == 3
    assert species["points"] == 16
    assert len(species["sightings"]) == 2


def test_resting_site_refuses_walk(store: Store) -> None:
    site_id = make_site(store)
    store.transition("birding_sites", site_id, "resting")
    with pytest.raises(ConflictError, match="is resting"):
        make_walk(store, site_id)
    store.transition("birding_sites", site_id, "open")
    assert make_walk(store, site_id) > 0


def test_rejected_sighting_frees_species(store: Store) -> None:
    walk_id = make_walk(store, make_site(store))
    sighting = birding.record_sighting(
        store, walk_id, "Sam", "bittern", "scarce", 1, "2027-05-10T06:00:00Z"
    )
    store.transition("birding_sightings", int(sighting["id"]), "rejected")
    again = birding.record_sighting(
        store, walk_id, "Sam", "bittern", "scarce", 2, "2027-05-10T06:30:00Z"
    )
    assert again["points"] == 8
    life = birding.life_list(store, "Sam")
    assert life["species_count"] == 0


def test_cli_site_lifecycle_and_species(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    site = birding.site_add(
        manager,
        {
            "code": "BIRD-L",
            "name": "Lifecycle Fen",
            "habitat": "coast",
            "hide_capacity": "12",
            "grid_ref": "TQ1234",
        },
    )
    site_id = str(site["id"])
    assert birding.site_rest(manager, {"id": site_id})["status"] == "resting"
    assert birding.site_reopen(manager, {"id": site_id})["status"] == "open"
    walk = birding.walk_plan(
        operator,
        {
            "site_id": site_id,
            "leader_name": "Kit",
            "walk_kind": "dawn",
            "starts_at": START,
            "ends_at": END,
            "sunrise_at": SUNRISE,
            "places": "6",
            "leaders": "1",
        },
    )
    sighting = birding.sighting(
        operator,
        {
            "walk_id": str(walk["id"]),
            "observer_name": "Sam",
            "species": "bittern",
            "rarity": "scarce",
            "birds_count": "1",
            "seen_at": "2027-05-10T06:00:00Z",
        },
    )
    birding.verify(operator, {"id": str(sighting["id"])})
    species = birding.species(manager, {"species": "bittern"})
    assert species["verified"] == 1
    assert birding.site_close(manager, {"id": site_id})["status"] == "closed"


def test_booking_noshow_keeps_fee(store: Store) -> None:
    walk_id = make_walk(store, make_site(store))
    booking = birding.book_walk(store, walk_id, "Sam", "member", "2027-05-01T09:00:00Z")
    store.transition("birding_bookings", int(booking["id"]), "no_show")
    position = birding.walk_position(store, walk_id)
    assert position["booked"] == 0
    assert position["fees_cents"] == 0


def test_walk_too_short_refused(store: Store) -> None:
    site_id = make_site(store)
    with pytest.raises(ValidationError, match="thirty minutes"):
        birding.plan_walk(
            store,
            site_id,
            "Jo Day",
            "day",
            "2027-05-10T10:00:00Z",
            "2027-05-10T10:15:00Z",
            SUNRISE,
            6,
            1,
        )
