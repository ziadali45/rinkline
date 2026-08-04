"""Reports and late services for the angling club.

Water inspection, due lists, standings, positions, and
the summary, split from permits and matches.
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
    catch_points,
    permit_days,
    permit_fee_cents,
    water_chemistry_ok,
)
from rinkline.errors import NotFoundError, ValidationError
from rinkline.store import Record, Store


def _lookup(rows: dict[int, Record], table: str, record_id: int) -> Record:
    """One row from a ``get_many`` batch, refusing a dangling id.

    Batched reports must refuse exactly as the per-row ``get``
    they replaced did, not leak a bare ``KeyError``.
    """
    try:
        return rows[record_id]
    except KeyError:
        raise NotFoundError(f"{table} #{record_id} does not exist") from None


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
    # Waters load in one id-set query and entry counts group in
    # SQL; neither grows a query per due match.
    waters = store.get_many("angling_waters", [int(row["water_id"]) for row in rows])
    entries = store.group_counts(
        "angling_entries",
        "match_id",
        where={
            "match_id": tuple(int(row["id"]) for row in rows),
            "status": ("entered", "checked_in"),
        },
    )
    for row in rows:
        row["water_code"] = _lookup(waters, "angling_waters", int(row["water_id"]))["code"]
        row["entries"] = entries.get(str(row["id"]), 0)
    return rows


def permits_expiring(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active permits ending inside a stated horizon."""
    rows = store.list_due("angling_permits", "ends_at", at, within_days, where={"status": "active"})
    members = store.get_many("angling_members", [int(row["member_id"]) for row in rows])
    waters = store.get_many("angling_waters", [int(row["water_id"]) for row in rows])
    for row in rows:
        row["member_name"] = _lookup(members, "angling_members", int(row["member_id"]))["name"]
        row["water_code"] = _lookup(waters, "angling_waters", int(row["water_id"]))["code"]
    return rows


def match_standings(store: Store, match_id: int) -> list[Record]:
    """Weigh-in ranking: total weight, biggest fish breaking ties."""
    store.get("angling_matches", match_id)
    entries = store.list(
        "angling_entries",
        where={"match_id": match_id, "status": ("checked_in", "entered")},
        order="peg_number",
    )
    members = store.get_many("angling_members", [int(entry["member_id"]) for entry in entries])
    catches_by_entry: dict[int, list[Record]] = {}
    if entries:
        for catch in store.list(
            "angling_catches",
            where={
                "entry_id": tuple(int(entry["id"]) for entry in entries),
                "status": "recorded",
            },
        ):
            catches_by_entry.setdefault(int(catch["entry_id"]), []).append(catch)
    table: list[Record] = []
    for entry in entries:
        catches = catches_by_entry.get(int(entry["id"]), [])
        table.append(
            {
                "entry_id": entry["id"],
                "member_id": entry["member_id"],
                "member_name": members[int(entry["member_id"])]["name"],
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
    catches = store.list(
        "angling_catches",
        where={
            "entry_id": tuple(int(entry["id"]) for entry in entries),
            "status": "recorded",
        },
    )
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
