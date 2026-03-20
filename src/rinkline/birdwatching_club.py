"""Birdwatching club: dawn walks, hide capacity, rarity points.

Rules unique to this slice:
- A dawn walk starts inside the chorus window around its
  stated sunrise, seated walks fit the hide, and one leader
  watches at most twelve walkers however the places divide.
- Walk fees follow the kind at the member kind's basis-point
  share with capacity counted in SQL, sightings sit inside
  their walk window, and one observer logs a species once
  per walk for rarity points plus a capped flock bonus.
- Leader, member, and observer names make the registers
  manager-only; walks, bookings, and sightings are operator
  work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.birdwatching_club_domain import (
    BOOKING_SPEC,
    HABITATS,
    MEMBER_KINDS,
    RARITIES,
    SIGHTING_SPEC,
    SITE_SPEC,
    SPECS,
    WALK_KINDS,
    WALK_SPEC,
    cancellation_refund_cents,
    dawn_offset_minutes,
    dawn_window_ok,
    exit_pupil_tenths,
    field_of_view_m,
    leaders_needed,
    migration_season,
    optics_verdict,
    quote_birdwatching,
    sighting_points,
    twilight_factor,
    walk_fee_cents,
)
from rinkline.birdwatching_club_services import (
    add_site,
    birdwatching_summary,
    book_walk,
    cancel_booking,
    life_list,
    plan_walk,
    record_sighting,
    site_position,
    species_sightings,
    walk_position,
)

__all__ = [
    "BOOKING_SPEC",
    "COMMANDS",
    "HABITATS",
    "MEMBER_KINDS",
    "RARITIES",
    "SIGHTING_SPEC",
    "SITE_SPEC",
    "SPECS",
    "WALK_KINDS",
    "WALK_SPEC",
    "add_site",
    "birdwatching_summary",
    "book_walk",
    "cancel_booking",
    "cancellation_refund_cents",
    "dawn_offset_minutes",
    "dawn_window_ok",
    "exit_pupil_tenths",
    "field_of_view_m",
    "leaders_needed",
    "life_list",
    "migration_season",
    "optics_verdict",
    "plan_walk",
    "quote_birdwatching",
    "record_sighting",
    "sighting_points",
    "site_position",
    "species_sightings",
    "twilight_factor",
    "walk_fee_cents",
    "walk_position",
]

catalogue = commands.catalogue_of(habitats=HABITATS, walk_kinds=WALK_KINDS, rarities=RARITIES)
list_sites = commands.lister("birding_sites", filters=("habitat", "status"))
list_walks = commands.lister(
    "birding_walks", order="starts_at", filters=("walk_kind", "status"), int_filters=("site_id",)
)
list_bookings = commands.lister(
    "birding_bookings", filters=("member_kind", "status"), int_filters=("walk_id",)
)
list_sightings = commands.lister(
    "birding_sightings", order="seen_at", filters=("rarity", "status"), int_filters=("walk_id",)
)
site_add = commands.delegate(add_site, "code", "name", "habitat", "hide_capacity:int", "grid_ref")
site_rest = commands.transitioner("birding_sites", "resting")
site_reopen = commands.transitioner("birding_sites", "open")
site_close = commands.transitioner("birding_sites", "closed")
walk_plan = commands.delegate(
    plan_walk,
    "site_id:int",
    "leader_name",
    "walk_kind",
    "starts_at",
    "ends_at",
    "sunrise_at",
    "places:int",
    "leaders:int",
)
walk_complete = commands.transitioner("birding_walks", "completed")
walk_cancel = commands.transitioner("birding_walks", "cancelled")
book = commands.delegate(book_walk, "walk_id:int", "member_name", "member_kind", "booked_at")
checkin = commands.transitioner("birding_bookings", "checked_in")
noshow = commands.transitioner("birding_bookings", "no_show")
cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at")
sighting = commands.delegate(
    record_sighting,
    "walk_id:int",
    "observer_name",
    "species",
    "rarity",
    "birds_count:int",
    "seen_at",
)
verify = commands.transitioner("birding_sightings", "verified")
reject = commands.transitioner("birding_sightings", "rejected")
position = commands.delegate(site_position, "id:int")
walk = commands.delegate(walk_position, "id:int")
lifelist = commands.delegate(life_list, "observer_name")
quote = commands.calculator(
    quote_birdwatching, "walk_kind", "member_kind", "magnification:int", "objective_mm:int"
)
species = commands.delegate(species_sightings, "species")
summary = commands.delegate(birdwatching_summary, "window")

COMMANDS = commands.registry(
    "birdwatching",
    ("catalogue", "Habitats, walk kinds, and rarities.", catalogue),
    ("quote", "Exact walk fee and optics verdict.", quote),
    ("sites", "Sites with hide capacities (manager).", list_sites),
    ("walks", "Walks with leader names (manager).", list_walks),
    ("bookings", "Bookings with member names (manager).", list_bookings),
    ("sightings", "Sightings with observer names (manager).", list_sightings),
    ("position", "Site walks and places (manager).", position),
    ("walk-position", "Walk bookings, fees, and species (manager).", walk),
    ("life-list", "Observer verified species (manager).", lifelist),
    ("species", "Verified sightings of one species (manager).", species),
    ("summary", "Birdwatching summary (manager).", summary),
    ("site-add", "Register a birding site.", site_add),
    ("site-rest", "Rest a site for the season.", site_rest),
    ("site-reopen", "Reopen a rested site.", site_reopen),
    ("site-close", "Close a site for good.", site_close),
    ("walk-plan", "Plan a walk inside its window.", walk_plan),
    ("walk-complete", "Complete a planned walk.", walk_complete),
    ("walk-cancel", "Cancel a planned walk.", walk_cancel),
    ("book", "Book a walk place.", book),
    ("checkin", "Check in a walk booking.", checkin),
    ("noshow", "Mark a booking no-show.", noshow),
    ("cancel", "Cancel a booking for a ladder refund.", cancel),
    ("sighting", "Record a sighting inside its walk.", sighting),
    ("verify", "Verify a reported sighting.", verify),
    ("reject", "Reject a reported sighting.", reject),
)
