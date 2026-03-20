"""Service layer for birdwatching_club: transactional logic.

Habitats, dawn windows, optics, rarity points, fees, and
specs live in ``birdwatching_club_domain``; this module
keeps sites, walks, bookings, and sightings, with walk
capacity counted in SQL inside the booking transaction and
life lists grouped in SQL by species.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.birdwatching_club_domain import (
    HABITATS,
    RARITIES,
    WALK_KINDS,
    cancellation_refund_cents,
    dawn_offset_minutes,
    leaders_needed,
    sighting_points,
    walk_fee_cents,
)
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.store import Record, Store


def add_site(
    store: Store, code: str, name: str, habitat: str, hide_capacity: int, grid_ref: str
) -> Record:
    """Register a birding site with its hide capacity."""
    return store.add(
        "birding_sites",
        code=code,
        name=name,
        habitat=habitat,
        hide_capacity=hide_capacity,
        grid_ref=grid_ref,
    )


def plan_walk(
    store: Store,
    site_id: int,
    leader_name: str,
    walk_kind: str,
    starts_at: str,
    ends_at: str,
    sunrise_at: str,
    places: int,
    leaders: int,
) -> Record:
    """Plan a walk; dawn starts answer to the stated sunrise."""
    parse_ts(starts_at, "starts_at")
    parse_ts(ends_at, "ends_at")
    parse_ts(sunrise_at, "sunrise_at")
    with store.transaction():
        row = store.add(
            "birding_walks",
            site_id=site_id,
            leader_name=leader_name,
            walk_kind=walk_kind,
            starts_at=starts_at,
            ends_at=ends_at,
            sunrise_at=sunrise_at,
            places=places,
            leaders=leaders,
        )
    row["dawn_offset_minutes"] = dawn_offset_minutes(starts_at, sunrise_at)
    row["leaders_needed"] = leaders_needed(places)
    return row


def book_walk(
    store: Store, walk_id: int, member_name: str, member_kind: str, booked_at: str
) -> Record:
    """Book a walk place; capacity and fee settle in transaction."""
    parse_ts(booked_at, "booked_at")
    with store.transaction():
        walk = store.get("birding_walks", walk_id)
        row = store.add(
            "birding_bookings",
            walk_id=walk_id,
            member_name=member_name,
            member_kind=member_kind,
            booked_at=booked_at,
            fee_cents=walk_fee_cents(str(walk["walk_kind"]), member_kind),
        )
        booked = store.count("birding_bookings", {"walk_id": walk_id, "status": "booked"})
    row["places_left"] = int(walk["places"]) - booked
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel a walk booking for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        booking = store.get("birding_bookings", booking_id)
        if booking["status"] != "booked":
            raise ConflictError(f"booking #{booking_id} is {booking['status']}")
        walk = store.get("birding_walks", int(booking["walk_id"]))
        refund = cancellation_refund_cents(
            int(booking["fee_cents"]), str(walk["starts_at"]), cancelled_at
        )
        return store.transition(
            "birding_bookings", booking_id, "cancelled", {"refund_cents": refund}
        )


def record_sighting(
    store: Store,
    walk_id: int,
    observer_name: str,
    species: str,
    rarity: str,
    birds_count: int,
    seen_at: str,
) -> Record:
    """Record a sighting; its points follow rarity and flock."""
    parse_ts(seen_at, "seen_at")
    with store.transaction():
        return store.add(
            "birding_sightings",
            walk_id=walk_id,
            observer_name=observer_name,
            species=species,
            rarity=rarity,
            birds_count=birds_count,
            points=sighting_points(rarity, birds_count),
            seen_at=seen_at,
        )


def site_position(store: Store, site_id: int) -> Record:
    """One site's walks, bookings, and sighting points in SQL."""
    site = store.get("birding_sites", site_id)
    return {
        "site": site,
        "walks_planned": store.count("birding_walks", {"site_id": site_id, "status": "planned"}),
        "walks_completed": store.count(
            "birding_walks", {"site_id": site_id, "status": "completed"}
        ),
        "places_offered": store.sum_field(
            "birding_walks", "places", {"site_id": site_id, "status": "planned"}
        ),
    }


def walk_position(store: Store, walk_id: int) -> Record:
    """One walk's bookings, fees, and species tally."""
    walk = store.get("birding_walks", walk_id)
    species = store.group_counts(
        "birding_sightings", "species", {"walk_id": walk_id, "status": "verified"}
    )
    return {
        "walk": walk,
        "booked": store.count("birding_bookings", {"walk_id": walk_id, "status": "booked"}),
        "fees_cents": store.sum_field(
            "birding_bookings", "fee_cents", {"walk_id": walk_id, "status": "booked"}
        ),
        "species_verified": len([name for name, n in species.items() if n > 0]),
        "points": store.sum_field(
            "birding_sightings", "points", {"walk_id": walk_id, "status": "verified"}
        ),
        "sightings_by_rarity": store.group_counts(
            "birding_sightings", "rarity", {"walk_id": walk_id}, choices=RARITIES
        ),
    }


def life_list(store: Store, observer_name: str) -> Record:
    """One observer's verified species and points, grouped in SQL."""
    species = store.group_counts(
        "birding_sightings",
        "species",
        {"observer_name": observer_name, "status": "verified"},
    )
    return {
        "observer_name": observer_name,
        "species": sorted(name for name, n in species.items() if n > 0),
        "species_count": len([name for name, n in species.items() if n > 0]),
        "points": store.sum_field(
            "birding_sightings",
            "points",
            {"observer_name": observer_name, "status": "verified"},
        ),
        "birds_counted": store.sum_field(
            "birding_sightings",
            "birds_count",
            {"observer_name": observer_name, "status": "verified"},
        ),
    }


def birdwatching_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sites, walks, bookings, and sightings in a window."""
    window = store.window(start, end)
    return {
        "sites_by_habitat": store.group_counts("birding_sites", "habitat", choices=HABITATS),
        "walks": window.count("birding_walks", "starts_at"),
        "walks_by_kind": store.group_counts("birding_walks", "walk_kind", choices=WALK_KINDS),
        "bookings": window.count("birding_bookings", "booked_at"),
        "fees_cents": store.sum_field(
            "birding_bookings", "fee_cents", {"status": ("booked", "checked_in")}
        ),
        "sightings_verified": store.count("birding_sightings", {"status": "verified"}),
        "points": window.total("birding_sightings", "points", "seen_at", status="verified"),
    }


def species_sightings(store: Store, species: str) -> Record:
    """Verified sightings of one species, oldest first, bounded."""
    rows = store.list(
        "birding_sightings",
        where={"species": species, "status": "verified"},
        order="seen_at",
        limit=100,
    )
    return {
        "species": species,
        "sightings": rows,
        "verified": store.count("birding_sightings", {"species": species, "status": "verified"}),
        "birds_counted": store.sum_field(
            "birding_sightings",
            "birds_count",
            {"species": species, "status": "verified"},
        ),
        "points": store.sum_field(
            "birding_sightings", "points", {"species": species, "status": "verified"}
        ),
    }
