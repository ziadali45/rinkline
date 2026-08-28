"""Service layer for ice_fishing: transactional domain logic.

Safety lines, bag limits, fees, and specs live in
``ice_fishing_domain``; this module keeps derbies, holes,
entries, and the weigh-in, with hole capacity counted in SQL
inside the entry transaction.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.ice_fishing_domain import (
    CATEGORIES,
    HEAVIEST_COUNTED,
    ZONES,
    catch_points,
    entry_fee_cents,
    ice_verdict,
    prize_split_cents,
    verified_share_bp,
)
from rinkline.store import Record, Store


def add_derby(
    store: Store,
    code: str,
    name: str,
    starts_at: str,
    ends_at: str,
    ice_thickness_mm: int,
) -> Record:
    """Plan a derby on ice thick enough to hold one."""
    row = store.add(
        "ice_fishing_derbies",
        code=code,
        name=name,
        starts_at=starts_at,
        ends_at=ends_at,
        ice_thickness_mm=ice_thickness_mm,
    )
    row["ice_verdict"] = ice_verdict(ice_thickness_mm, 0)
    return row


def drill_hole(store: Store, derby_id: int, hole_number: int, zone: str) -> Record:
    """Drill one numbered hole in a zone of an open derby field."""
    with store.transaction():
        derby = store.get("ice_fishing_derbies", derby_id)
        if derby["status"] in ("closed", "cancelled"):
            raise ConflictError(f"derby {derby['code']} is {derby['status']}")
        return store.add("ice_fishing_holes", derby_id=derby_id, hole_number=hole_number, zone=zone)


def enter_derby(store: Store, derby_id: int, angler_name: str, category: str) -> Record:
    """Enter an angler; drilled holes cap the field, counted in SQL."""
    with store.transaction():
        derby = store.get("ice_fishing_derbies", derby_id)
        holes = store.count("ice_fishing_holes", {"derby_id": derby_id})
        entered = store.count(
            "ice_fishing_entries",
            {"derby_id": derby_id, "status": ("entered", "checked_in")},
        )
        # A duplicate entry consumes no new hole, so it is refused
        # as a duplicate even when the field is already full; the
        # spec hook repeats this for direct writes.
        same = store.count(
            "ice_fishing_entries",
            {
                "derby_id": derby_id,
                "angler_name": angler_name,
                "status": ("entered", "checked_in"),
            },
        )
        if same:
            raise ConflictError(f"{angler_name} already entered {derby['code']}")
        if entered >= holes:
            raise ConflictError(f"derby {derby['code']} has {holes} holes and {entered} anglers")
        verdict = ice_verdict(int(derby["ice_thickness_mm"]), entered + 1)
        if verdict == "unsafe":
            raise ConflictError(
                f"ice at {derby['ice_thickness_mm']} mm is unsafe for {entered + 1} anglers"
            )
        row = store.add(
            "ice_fishing_entries",
            derby_id=derby_id,
            angler_name=angler_name,
            category=category,
            fee_cents=entry_fee_cents(category),
        )
    row["holes_left"] = holes - entered - 1
    return row


def assign_hole(store: Store, entry_id: int, hole_id: int) -> Record:
    """Seat an entered angler at one available hole of their derby."""
    with store.transaction():
        entry = store.get("ice_fishing_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        if entry.get("hole_id"):
            raise ConflictError(f"entry #{entry_id} already holds a hole")
        hole = store.get("ice_fishing_holes", hole_id)
        if int(hole["derby_id"]) != int(entry["derby_id"]):
            raise ValidationError("hole belongs to a different derby")
        if hole["status"] != "available":
            raise ConflictError(f"hole {hole['hole_number']} is {hole['status']}")
        store.transition("ice_fishing_holes", hole_id, "occupied")
        return store.patch("ice_fishing_entries", entry_id, hole_id=hole_id)


def check_in(store: Store, entry_id: int, checked_at: str) -> Record:
    """Check an angler in at their hole before the derby window ends."""
    moment = parse_ts(checked_at, "checked_at")
    with store.transaction():
        entry = store.get("ice_fishing_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        if not entry.get("hole_id"):
            raise ConflictError(f"entry #{entry_id} holds no hole to check in at")
        derby = store.get("ice_fishing_derbies", int(entry["derby_id"]))
        if derby["status"] != "open":
            raise ConflictError(f"derby {derby['code']} is {derby['status']}")
        if moment > parse_ts(str(derby["ends_at"])):
            raise ValidationError("checked_at sits after the derby ends")
        return store.transition("ice_fishing_entries", entry_id, "checked_in")


def record_catch(
    store: Store,
    entry_id: int,
    species: str,
    weight_grams: int,
    length_mm: int,
    caught_at: str,
    verifier_name: str = "",
) -> Record:
    """Weigh a catch for a checked-in angler, bag limit in SQL."""
    parse_ts(caught_at, "caught_at")
    with store.transaction():
        entry = store.get("ice_fishing_entries", entry_id)
        if entry["status"] != "checked_in":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        return store.add(
            "ice_fishing_catches",
            entry_id=entry_id,
            species=species,
            weight_grams=weight_grams,
            length_mm=length_mm,
            caught_at=caught_at,
            verifier_name=verifier_name,
            points=catch_points(species, weight_grams, length_mm),
        )


def verify_catch(store: Store, catch_id: int) -> Record:
    """Verify a recorded catch so its points reach the board."""
    with store.transaction():
        catch = store.get("ice_fishing_catches", catch_id)
        if catch["status"] != "recorded":
            raise ConflictError(f"catch #{catch_id} is {catch['status']}")
        return store.transition("ice_fishing_catches", catch_id, "verified")


def leaderboard(store: Store, derby_id: int) -> list[Record]:
    """Anglers ranked by their heaviest verified fish, in SQL."""
    derby = store.get("ice_fishing_derbies", derby_id)
    rows = store.conn.execute(
        "SELECT entry_id, angler_name, SUM(points) AS points,"
        " SUM(weight_grams) AS grams, COUNT(*) AS fish FROM ("
        " SELECT catches.entry_id AS entry_id,"
        " entries.angler_name AS angler_name,"
        " catches.points AS points, catches.weight_grams AS weight_grams,"
        " ROW_NUMBER() OVER (PARTITION BY catches.entry_id"
        " ORDER BY catches.points DESC, catches.id) AS rank"
        " FROM ice_fishing_catches AS catches"
        " JOIN ice_fishing_entries AS entries ON entries.id = catches.entry_id"
        " WHERE entries.derby_id = ? AND catches.status = ?"
        ") WHERE rank <= ? GROUP BY entry_id, angler_name"
        " ORDER BY points DESC, grams DESC, entry_id",
        (derby_id, "verified", HEAVIEST_COUNTED),
    ).fetchall()
    pot = store.sum_field(
        "ice_fishing_entries",
        "fee_cents",
        {"derby_id": derby_id, "status": ("entered", "checked_in")},
    )
    shares = prize_split_cents(pot)
    board: list[Record] = []
    for place, row in enumerate(rows, start=1):
        board.append(
            {
                "place": place,
                "derby_code": derby["code"],
                "entry_id": int(row["entry_id"]),
                "angler_name": str(row["angler_name"]),
                "points": int(row["points"]),
                "grams": int(row["grams"]),
                "fish_counted": int(row["fish"]),
                "prize_cents": shares[place - 1] if place <= len(shares) else 0,
            }
        )
    return board


def close_derby(store: Store, derby_id: int, closed_at: str) -> Record:
    """Close a derby after its window, weigh-ins all resolved."""
    moment = parse_ts(closed_at, "closed_at")
    with store.transaction():
        derby = store.get("ice_fishing_derbies", derby_id)
        if derby["status"] != "open":
            raise ConflictError(f"derby {derby['code']} is {derby['status']}")
        if moment < parse_ts(str(derby["ends_at"])):
            raise ValidationError("closed_at sits before the derby ends")
        entry_ids = tuple(
            int(row["id"])
            for row in store.list("ice_fishing_entries", where={"derby_id": derby_id})
        )
        unresolved = store.count(
            "ice_fishing_catches",
            {"entry_id": entry_ids, "status": "recorded"},
        )
        if unresolved:
            raise ConflictError(f"{unresolved} catches still await a verdict")
        row = store.transition("ice_fishing_derbies", derby_id, "closed")
    row["board"] = leaderboard(store, derby_id)
    return row


def derby_position(store: Store, derby_id: int) -> Record:
    """One derby's standing: holes, fees, and verified weight."""
    derby = store.get("ice_fishing_derbies", derby_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("ice_fishing_entries", where={"derby_id": derby_id})
    )
    return {
        "derby": derby,
        "ice_verdict": ice_verdict(int(derby["ice_thickness_mm"]), len(entry_ids)),
        "holes_drilled": store.count("ice_fishing_holes", {"derby_id": derby_id}),
        "holes_occupied": store.count(
            "ice_fishing_holes", {"derby_id": derby_id, "status": "occupied"}
        ),
        "entries_by_category": store.group_counts(
            "ice_fishing_entries",
            "category",
            {"derby_id": derby_id},
            choices=CATEGORIES,
        ),
        "fees_cents": store.sum_field(
            "ice_fishing_entries",
            "fee_cents",
            {"derby_id": derby_id, "status": ("entered", "checked_in")},
        ),
        "verified_grams": store.sum_field(
            "ice_fishing_catches",
            "weight_grams",
            {"entry_id": entry_ids, "status": "verified"},
        ),
    }


def hole_map(store: Store, derby_id: int) -> Record:
    """Drilled holes by zone and state, grouped in SQL."""
    derby = store.get("ice_fishing_derbies", derby_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("ice_fishing_entries", where={"derby_id": derby_id})
    )
    verified = store.count("ice_fishing_catches", {"entry_id": entry_ids, "status": "verified"})
    weighed = store.count(
        "ice_fishing_catches",
        {"entry_id": entry_ids, "status": ("verified", "recorded", "rejected")},
    )
    return {
        "derby_code": derby["code"],
        "holes_by_zone": store.group_counts(
            "ice_fishing_holes", "zone", {"derby_id": derby_id}, choices=ZONES
        ),
        "holes_by_status": store.group_counts(
            "ice_fishing_holes",
            "status",
            {"derby_id": derby_id},
            choices=("available", "occupied", "closed"),
        ),
        "verified_share_bp": verified_share_bp(verified, weighed),
    }
