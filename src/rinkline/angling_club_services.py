"""Service layer for the angling club: permits, matches, weigh-ins.

Species points, bag limits, validators, and specs live in
``angling_club_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.angling_club_domain import (
    CATEGORIES,
    ENTRY_STATUSES,
    MATCH_STATUSES,
    PERMIT_STATUSES,
    SPECIES,
    SPECIMEN_GRAMS,
    WATER_KINDS,
    WATER_STATUSES,
    average_fish_grams,
    catch_points,
    is_specimen,
    permit_days,
    permit_fee_cents,
    water_chemistry_ok,
)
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


def inspect_water(
    store: Store,
    water_id: int,
    checked_at: str,
    checker_name: str,
    oxygen_x10: int,
    ph_x10: int,
) -> Record:
    """Check water chemistry; a failure closes the water."""
    passed = water_chemistry_ok(oxygen_x10, ph_x10)
    water = store.get("angling_waters", water_id)
    with store.transaction():
        row = store.add(
            "angling_inspections",
            water_id=water_id,
            checked_at=checked_at,
            checker_name=checker_name,
            oxygen_x10=oxygen_x10,
            ph_x10=ph_x10,
            passed=1 if passed else 0,
        )
        if not passed and water["status"] == "available":
            store.transition("angling_waters", water_id, "closed")
        if passed and water["status"] == "closed":
            store.transition("angling_waters", water_id, "available")
    row["water_status"] = store.get("angling_waters", water_id)["status"]
    return row


def matches_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled matches starting inside a stated horizon."""
    rows = store.list_due(
        "angling_matches", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["water_code"] = store.get("angling_waters", int(row["water_id"]))["code"]
        row["entries"] = store.count(
            "angling_entries",
            {"match_id": int(row["id"]), "status": ("entered", "checked_in")},
        )
    return rows


def permits_expiring(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active permits ending inside a stated horizon."""
    rows = store.list_due("angling_permits", "ends_at", at, within_days, where={"status": "active"})
    for row in rows:
        row["member_name"] = store.get("angling_members", int(row["member_id"]))["name"]
        row["water_code"] = store.get("angling_waters", int(row["water_id"]))["code"]
    return rows


def match_standings(store: Store, match_id: int) -> list[Record]:
    """Weigh-in ranking: total weight, biggest fish breaking ties."""
    store.get("angling_matches", match_id)
    entries = store.list(
        "angling_entries",
        where={"match_id": match_id, "status": ("checked_in", "entered")},
        order="peg_number",
    )
    table: list[Record] = []
    for entry in entries:
        catches = store.list(
            "angling_catches", where={"entry_id": int(entry["id"]), "status": "recorded"}
        )
        table.append(
            {
                "entry_id": entry["id"],
                "member_id": entry["member_id"],
                "member_name": store.get("angling_members", int(entry["member_id"]))["name"],
                "peg_number": entry["peg_number"],
                "fish": len(catches),
                "weight_grams": sum(int(row["weight_grams"]) for row in catches),
                "points": sum(int(row["points"]) for row in catches),
                "biggest_grams": max((int(row["weight_grams"]) for row in catches), default=0),
                "specimens": sum(int(row["specimen"]) for row in catches),
            }
        )
    table.sort(
        key=lambda row: (
            -int(row["weight_grams"]),
            -int(row["biggest_grams"]),
            int(row["peg_number"]),
        )
    )
    for rank, row in enumerate(table, start=1):
        row["rank"] = rank
    return table


def member_position(store: Store, member_id: int) -> Record:
    """Permits, matches, catches, and specimens for one member."""
    member = store.get("angling_members", member_id)
    entries = store.list("angling_entries", where={"member_id": member_id})
    catches = [
        row
        for entry in entries
        for row in store.list(
            "angling_catches", where={"entry_id": int(entry["id"]), "status": "recorded"}
        )
    ]
    return {
        "member_id": member_id,
        "name": member["name"],
        "category": member["category"],
        "status": member["status"],
        "permits_active": store.count(
            "angling_permits", {"member_id": member_id, "status": "active"}
        ),
        "permit_fees_cents": store.sum_field(
            "angling_permits", "fee_cents", {"member_id": member_id}
        ),
        "matches_entered": len(entries),
        "fish_caught": len(catches),
        "weight_grams": sum(int(row["weight_grams"]) for row in catches),
        "specimens": sum(int(row["specimen"]) for row in catches),
        "biggest_grams": max((int(row["weight_grams"]) for row in catches), default=0),
    }


def water_position(store: Store, water_id: int) -> Record:
    """Permits, matches, stockings, and chemistry for one water."""
    water = store.get("angling_waters", water_id)
    latest = store.latest("angling_inspections", where={"water_id": water_id}, order="checked_at")
    return {
        "water_id": water_id,
        "code": water["code"],
        "kind": water["kind"],
        "pegs_count": water["pegs_count"],
        "status": water["status"],
        "permits_active": store.count(
            "angling_permits", {"water_id": water_id, "status": "active"}
        ),
        "matches": store.count("angling_matches", {"water_id": water_id}),
        "stocked_fish": store.sum_field(
            "angling_stockings", "fish_count", {"water_id": water_id, "status": "recorded"}
        ),
        "stocked_grams": store.sum_field(
            "angling_stockings", "total_grams", {"water_id": water_id, "status": "recorded"}
        ),
        "last_oxygen_x10": latest["oxygen_x10"] if latest else None,
        "last_passed": latest["passed"] if latest else None,
    }


def angling_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Waters, permits, matches, catches, and stockings in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("waters_by_kind", "angling_waters", "kind", WATER_KINDS),
                ("waters_by_status", "angling_waters", "status", WATER_STATUSES),
                ("members_by_category", "angling_members", "category", CATEGORIES),
                ("permits_by_status", "angling_permits", "status", PERMIT_STATUSES),
                ("matches_by_status", "angling_matches", "status", MATCH_STATUSES),
                ("entries_by_status", "angling_entries", "status", ENTRY_STATUSES),
                ("catches_by_species", "angling_catches", "species", SPECIES),
            )
        ),
        "permits": window.count("angling_permits", "starts_at"),
        "matches": window.count("angling_matches", "starts_at"),
        "catches": window.count("angling_catches", "caught_at", status="recorded"),
        "catch_weight_grams": window.total(
            "angling_catches", "weight_grams", "caught_at", status="recorded"
        ),
        "stocked_fish": window.total(
            "angling_stockings", "fish_count", "stocked_at", status="recorded"
        ),
    }


def quote_angling(category: str, starts_at: str, ends_at: str, species: str) -> Record:
    """Permit fee and specimen line for a stated category and fish."""
    if species not in SPECIMEN_GRAMS:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    return {
        "permit_days": permit_days(starts_at, ends_at),
        "permit_fee_cents": permit_fee_cents(category, starts_at, ends_at),
        "specimen_grams": SPECIMEN_GRAMS[species],
        "points_for_specimen": catch_points(species, SPECIMEN_GRAMS[species]),
    }
