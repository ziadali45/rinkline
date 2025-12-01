"""Service layer for the angling club: permits, matches, weigh-ins.

Species points, bag limits, validators, and specs live in
``angling_club_domain``; inspection, standings, positions,
and the summary live in ``angling_club_reports``.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.angling_club_domain import (
    average_fish_grams,
    catch_points,
    is_specimen,
    permit_fee_cents,
)
from rinkline.angling_club_reports import angling_summary as angling_summary
from rinkline.angling_club_reports import inspect_water as inspect_water
from rinkline.angling_club_reports import match_standings as match_standings
from rinkline.angling_club_reports import matches_due as matches_due
from rinkline.angling_club_reports import member_position as member_position
from rinkline.angling_club_reports import permits_expiring as permits_expiring
from rinkline.angling_club_reports import quote_angling as quote_angling
from rinkline.angling_club_reports import water_position as water_position
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def issue_permit(
    store: Store, member_id: int, water_id: int, starts_at: str, ends_at: str
) -> Record:
    """Issue a permit; fee follows the member's category."""
    member = store.get("angling_members", member_id)
    fee = permit_fee_cents(str(member["category"]), starts_at, ends_at)
    row = store.add(
        "angling_permits",
        member_id=member_id,
        water_id=water_id,
        starts_at=starts_at,
        ends_at=ends_at,
        fee_cents=fee,
    )
    return row


def revoke_permit(store: Store, permit_id: int) -> Record:
    """Revoke an active permit, e.g. after a rule breach."""
    return store.transition("angling_permits", permit_id, "revoked")


def expire_permits(store: Store, at: datetime) -> list[Record]:
    """Expire active permits whose end has passed at ``at``."""
    rows = store.list_compared(
        "angling_permits",
        "ends_at",
        "<=",
        format_ts(at),
        where={"status": "active"},
    )
    expired = []
    for row in rows:
        expired.append(store.transition("angling_permits", int(row["id"]), "expired"))
    return expired


def schedule_match(
    store: Store,
    water_id: int,
    title: str,
    starts_at: str,
    ends_at: str,
    entry_fee_cents: int,
) -> Record:
    """Schedule a match on a water."""
    return store.add(
        "angling_matches",
        water_id=water_id,
        title=title,
        starts_at=starts_at,
        ends_at=ends_at,
        entry_fee_cents=entry_fee_cents,
    )


def enter_match(store: Store, match_id: int, member_id: int, peg_number: int) -> Record:
    """Enter a member at a drawn peg; pegs and members are unique."""
    return store.add(
        "angling_entries", match_id=match_id, member_id=member_id, peg_number=peg_number
    )


def check_in_entry(store: Store, entry_id: int) -> Record:
    """Check an entered angler in at the peg draw."""
    return store.transition("angling_entries", entry_id, "checked_in")


def withdraw_entry(store: Store, entry_id: int) -> Record:
    """Withdraw an entry, freeing its peg."""
    return store.transition("angling_entries", entry_id, "withdrawn")


def start_match(store: Store, match_id: int) -> Record:
    """Start a match once at least two anglers are checked in."""
    store.get_in("angling_matches", match_id, ("scheduled",), "angling match")
    checked = store.count("angling_entries", {"match_id": match_id, "status": "checked_in"})
    if checked < 2:
        raise ConflictError("a match needs at least two checked-in anglers")
    row = store.transition("angling_matches", match_id, "in_progress")
    row["anglers"] = checked
    return row


def complete_match(store: Store, match_id: int, at: datetime) -> Record:
    """Complete a match at or after its stated end."""
    match = store.get_in("angling_matches", match_id, ("in_progress",), "angling match")
    if at < parse_ts(str(match["ends_at"])):
        raise ValidationError("match cannot complete before its ends_at")
    return store.transition("angling_matches", match_id, "completed")


def cancel_match(store: Store, match_id: int) -> Record:
    """Cancel a match that will not be fished."""
    return store.transition("angling_matches", match_id, "cancelled")


def record_catch(
    store: Store,
    entry_id: int,
    species: str,
    weight_grams: int,
    length_mm: int,
    caught_at: str,
    returned: bool,
) -> Record:
    """Weigh a fish in; points and specimen flag are derived.

    The catch must fall inside the match window, and the bag
    and keepnet limits are enforced in the same transaction
    by the spec validator.
    """
    entry = store.get("angling_entries", entry_id)
    match = store.get("angling_matches", int(entry["match_id"]))
    if match["status"] != "in_progress":
        raise ConflictError(f"match is {match['status']}; catches need it in progress")
    caught = parse_ts(caught_at, "caught_at")
    if not parse_ts(str(match["starts_at"])) <= caught <= parse_ts(str(match["ends_at"])):
        raise ValidationError("caught_at sits outside the match window")
    points = catch_points(species, weight_grams)
    specimen = is_specimen(species, weight_grams)
    row = store.add(
        "angling_catches",
        entry_id=entry_id,
        species=species,
        weight_grams=weight_grams,
        length_mm=length_mm,
        caught_at=caught_at,
        returned=returned,
        points=points,
        specimen=specimen,
    )
    row["specimen"] = specimen
    row["keepnet_grams"] = store.sum_field(
        "angling_catches", "weight_grams", {"entry_id": entry_id, "status": "recorded"}
    )
    return row


def stock_water(
    store: Store,
    water_id: int,
    species: str,
    fish_count: int,
    total_grams: int,
    supplier_name: str,
    stocked_at: str,
    cost_cents: int,
) -> Record:
    """Record a stocking; average fish weight is stated back."""
    water = store.get("angling_waters", water_id)
    if water["status"] == "retired":
        raise ConflictError("water is retired")
    row = store.add(
        "angling_stockings",
        water_id=water_id,
        species=species,
        fish_count=fish_count,
        total_grams=total_grams,
        supplier_name=supplier_name,
        stocked_at=stocked_at,
        cost_cents=cost_cents,
    )
    row["average_fish_grams"] = average_fish_grams(total_grams, fish_count)
    return row
