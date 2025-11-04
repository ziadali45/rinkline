"""Service layer for the photography club: transactional logic.

Constants, pure optics rules, validators, and specs live in
``photography_club_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.errors import ConflictError, ValidationError
from rinkline.photography_club_domain import (
    BOOKING_STATUSES,
    CATEGORIES,
    ENTRY_STATUSES,
    MEMBER_TIERS,
    OUTING_STATUSES,
    PAPERS,
    SENSORS,
    effective_focal_mm,
    hyperfocal_mm,
    megapixels_needed,
    outing_fee_cents,
    print_cost_cents,
    weighted_score_bp,
)
from rinkline.store import Record, Store


def book_outing(store: Store, outing_id: int, member_id: int) -> Record:
    """Book an outing place; tier fee and capacity checked live."""
    outing = store.get("photo_outings", outing_id)
    member = store.get("photo_members", member_id)
    fee = outing_fee_cents(int(outing["fee_cents"]), str(member["tier"]))
    row = store.add("photo_bookings", outing_id=outing_id, member_id=member_id, fee_cents=fee)
    row["fee_cents"] = fee
    row["member_name"] = member["name"]
    row["places_left"] = int(outing["capacity"]) - store.count(
        "photo_bookings", {"outing_id": outing_id, "status": ("booked", "checked_in")}
    )
    return row


def check_in_booking(store: Store, booking_id: int) -> Record:
    """Mark a booked member as arrived at the outing."""
    return store.transition("photo_bookings", booking_id, "checked_in")


def cancel_booking(store: Store, booking_id: int) -> Record:
    """Cancel a booking, freeing its outing place."""
    return store.transition("photo_bookings", booking_id, "cancelled")


def submit_entry(
    store: Store, member_id: int, title: str, category: str, submitted_at: str
) -> Record:
    """Submit a competition entry under the per-member cap."""
    row = store.add(
        "photo_entries",
        member_id=member_id,
        title=title,
        category=category,
        submitted_at=submitted_at,
    )
    row["entries_live"] = store.count(
        "photo_entries", {"member_id": member_id, "status": ("submitted", "judged")}
    )
    return row


def judge_entry(
    store: Store,
    entry_id: int,
    judge_name: str,
    judged_at: str,
    composition: int,
    technical: int,
    impact: int,
) -> Record:
    """Record one judge's marks; the entry carries the mean score."""
    score = weighted_score_bp(composition, technical, impact)
    entry = store.get_in("photo_entries", entry_id, ("submitted", "judged"), "entry")
    with store.transaction():
        row = store.add(
            "photo_scores",
            entry_id=entry_id,
            judge_name=judge_name,
            judged_at=judged_at,
            composition=composition,
            technical=technical,
            impact=impact,
            score_bp=score,
        )
        scores = store.list("photo_scores", where={"entry_id": entry_id, "status": "recorded"})
        mean = sum(int(item["score_bp"]) for item in scores) // len(scores)
        store.patch("photo_entries", entry_id, score_bp=mean)
        if entry["status"] == "submitted":
            store.transition("photo_entries", entry_id, "judged")
    row["score_bp"] = score
    row["mean_score_bp"] = mean
    row["judges"] = len(scores)
    return row


def order_print(
    store: Store, entry_id: int, ordered_at: str, width_mm: int, height_mm: int, paper: str
) -> Record:
    """Order a print of an entry; cost computed from area and paper."""
    cost = print_cost_cents(width_mm, height_mm, paper)
    row = store.add(
        "photo_prints",
        entry_id=entry_id,
        ordered_at=ordered_at,
        width_mm=width_mm,
        height_mm=height_mm,
        paper=paper,
        cost_cents=cost,
    )
    row["cost_cents"] = cost
    row["megapixels_needed"] = megapixels_needed(width_mm, height_mm, 300)
    return row


def collect_print(store: Store, print_id: int) -> Record:
    """Collect a printed order from the club shelf."""
    printed = store.get_in("photo_prints", print_id, ("ordered", "printed"), "print")
    if printed["status"] == "ordered":
        store.transition("photo_prints", print_id, "printed")
    return store.transition("photo_prints", print_id, "collected")


def loan_camera(store: Store, camera_id: int) -> Record:
    """Loan a club camera body to a member for an outing."""
    return store.transition("photo_cameras", camera_id, "on_loan")


def return_camera(store: Store, camera_id: int) -> Record:
    """Return a loaned camera body to the cabinet."""
    return store.transition("photo_cameras", camera_id, "available")


def outings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled outings starting inside a stated horizon."""
    rows = store.list_due(
        "photo_outings", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["booked"] = store.count(
            "photo_bookings", {"outing_id": row["id"], "status": ("booked", "checked_in")}
        )
        row["places_left"] = int(row["capacity"]) - int(row["booked"])
    return rows


def member_position(store: Store, member_id: int) -> Record:
    """Bookings, entries, mean score, and prints for one member."""
    member = store.get("photo_members", member_id)
    entries = store.list("photo_entries", where={"member_id": member_id})
    judged = [row for row in entries if row["status"] == "judged"]
    best = max((int(row["score_bp"]) for row in judged), default=0)
    return {
        "member_id": member_id,
        "name": member["name"],
        "tier": member["tier"],
        "status": member["status"],
        "bookings": store.count("photo_bookings", {"member_id": member_id}),
        "outing_fees_cents": store.sum_field(
            "photo_bookings", "fee_cents", {"member_id": member_id, "status": "checked_in"}
        ),
        "entries": len(entries),
        "entries_judged": len(judged),
        "best_score_bp": best,
        "prints": store.count(
            "photo_prints",
            {"entry_id": tuple(int(row["id"]) for row in entries) or (0,)},
        ),
    }


def outing_position(store: Store, outing_id: int) -> Record:
    """Bookings, fees, and places left for one outing."""
    outing = store.get("photo_outings", outing_id)
    booked = store.count(
        "photo_bookings", {"outing_id": outing_id, "status": ("booked", "checked_in")}
    )
    if booked > int(outing["capacity"]):
        raise ConflictError("outing holds more bookings than its capacity")
    return {
        "outing_id": outing_id,
        "title": outing["title"],
        "location": outing["location"],
        "status": outing["status"],
        "capacity": outing["capacity"],
        "booked": booked,
        "places_left": int(outing["capacity"]) - booked,
        "checked_in": store.count(
            "photo_bookings", {"outing_id": outing_id, "status": "checked_in"}
        ),
        "fees_cents": store.sum_field(
            "photo_bookings",
            "fee_cents",
            {"outing_id": outing_id, "status": ("booked", "checked_in")},
        ),
        "members": sorted(
            str(store.get("photo_members", int(row["member_id"]))["name"])
            for row in store.list(
                "photo_bookings",
                where={"outing_id": outing_id, "status": ("booked", "checked_in")},
            )
        ),
    }


def leaderboard(store: Store, category: str, limit: int) -> list[Record]:
    """Judged entries in a category, best mean score first."""
    if category not in CATEGORIES:
        raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}")
    if not 1 <= limit <= 100:
        raise ValidationError("limit must sit 1-100")
    rows = store.list(
        "photo_entries", where={"category": category, "status": "judged"}, order="score_bp"
    )
    rows.sort(key=lambda item: (-int(item["score_bp"]), int(item["id"])))
    for row in rows[:limit]:
        row["member_name"] = store.get("photo_members", int(row["member_id"]))["name"]
        row["judges"] = store.count("photo_scores", {"entry_id": row["id"], "status": "recorded"})
    return rows[:limit]


def photography_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Cameras, outings, entries, scores, and prints in a window."""
    window = store.window(start, end)
    return {
        "cameras_by_sensor": store.group_counts("photo_cameras", "sensor", choices=SENSORS),
        "members_by_tier": store.group_counts("photo_members", "tier", choices=MEMBER_TIERS),
        "outings": window.count("photo_outings", "starts_at"),
        "outings_by_status": store.group_counts("photo_outings", "status", choices=OUTING_STATUSES),
        "bookings_by_status": store.group_counts(
            "photo_bookings", "status", choices=BOOKING_STATUSES
        ),
        "entries": window.count("photo_entries", "submitted_at"),
        "entries_by_category": store.group_counts("photo_entries", "category", choices=CATEGORIES),
        "entries_by_status": store.group_counts("photo_entries", "status", choices=ENTRY_STATUSES),
        "scores": window.count("photo_scores", "judged_at", status="recorded"),
        "prints": window.count("photo_prints", "ordered_at"),
        "prints_by_paper": store.group_counts("photo_prints", "paper", choices=PAPERS),
        "print_cost_cents": store.sum_field("photo_prints", "cost_cents", {"status": "collected"}),
    }


def quote_photography(
    focal_mm: int, sensor: str, aperture_tenths: int, width_mm: int, height_mm: int
) -> Record:
    """Effective focal length, hyperfocal distance, and print need."""
    return {
        "sensor": sensor,
        "effective_focal_mm": effective_focal_mm(focal_mm, sensor),
        "hyperfocal_mm": hyperfocal_mm(focal_mm, aperture_tenths, sensor),
        "megapixels_needed": megapixels_needed(width_mm, height_mm, 300),
        "print_cost_cents": print_cost_cents(width_mm, height_mm, "lustre"),
    }
