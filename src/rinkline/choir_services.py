"""Service layer for the choir: transactional domain logic.

Constants, pure balance/programme rules, validators, and specs
live in ``choir_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.choir_domain import (
    PERFORMANCE_STATUSES,
    REHEARSAL_STATUSES,
    SINGER_STATUSES,
    VOICE_PARTS,
    attendance_basis_points,
    audition_passes,
    balance_basis_points,
    performance_eligible,
    programme_seconds,
    ticket_fee_cents,
    weakest_part,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def register_singer(
    store: Store,
    name: str,
    email: str,
    part: str,
    range_semitones: int,
    sight_reading_bp: int,
    joined_at: str,
) -> Record:
    """Register a singer who passes the part's audition bar."""
    if not audition_passes(part, range_semitones, sight_reading_bp):
        raise ConflictError(f"audition does not clear the {part} bar")
    row = store.add(
        "choir_singers",
        name=name,
        email=email,
        part=part,
        range_semitones=range_semitones,
        sight_reading_bp=sight_reading_bp,
        joined_at=joined_at,
    )
    row["part"] = part
    return row


def mark_attendance(store: Store, rehearsal_id: int, singer_id: int, present: bool) -> Record:
    """Mark one singer present or absent at a rehearsal."""
    row = store.add(
        "choir_attendance",
        rehearsal_id=rehearsal_id,
        singer_id=singer_id,
        present=1 if present else 0,
    )
    row["present"] = 1 if present else 0
    return row


def singer_eligibility(store: Store, singer_id: int) -> Record:
    """Attendance share and performance eligibility for a singer.

    Held rehearsals are counted in SQL; only the singer's own
    attendance rows are read, never the whole register.
    """
    singer = store.get("choir_singers", singer_id)
    held = store.count("choir_rehearsals", {"status": "held"})
    attended = store.count(
        "choir_attendance",
        {"singer_id": singer_id, "status": "recorded", "present": 1},
    )
    return {
        "singer_id": singer_id,
        "name": singer["name"],
        "part": singer["part"],
        "rehearsals_held": held,
        "rehearsals_attended": attended,
        "attendance_basis_points": attendance_basis_points(attended, held) if held else 0,
        "eligible": performance_eligible(attended, held),
    }


def add_programme_piece(store: Store, performance_id: int, piece_id: int, position: int) -> Record:
    """Place a piece in a programme at a stated position."""
    piece = store.get("choir_pieces", piece_id)
    if piece["status"] != "available":
        raise ConflictError(f"piece is {piece['status']}")
    row = store.add(
        "choir_programme_items",
        performance_id=performance_id,
        piece_id=piece_id,
        position=position,
    )
    row["title"] = piece["title"]
    row["duration_seconds"] = piece["duration_seconds"]
    return row


def issue_copy(store: Store, piece_id: int, singer_id: int, issued_at: str) -> Record:
    """Issue one library copy; stock counted live across issues."""
    piece = store.get("choir_pieces", piece_id)
    row = store.add(
        "choir_copy_issues", piece_id=piece_id, singer_id=singer_id, issued_at=issued_at
    )
    issued = store.count(
        "choir_copy_issues", {"piece_id": piece_id, "status": "recorded", "returned": 0}
    )
    row["copies_left"] = int(piece["copies"]) - issued
    return row


def return_copy(store: Store, issue_id: int) -> Record:
    """Return an issued copy to the library shelf."""
    issue = store.get("choir_copy_issues", issue_id)
    if int(issue["returned"]):
        raise ConflictError("copy is already returned")
    row = store.patch("choir_copy_issues", issue_id, returned=1)
    row["returned"] = 1
    return row


def choir_balance(store: Store) -> Record:
    """Active singers per part, shares, and the weakest part."""
    counts = {
        part: store.count("choir_singers", {"part": part, "status": "active"})
        for part in VOICE_PARTS
    }
    return {
        "singers_by_part": counts,
        "balance_basis_points": balance_basis_points(counts),
        "weakest_part": weakest_part(counts),
        "active_singers": sum(counts.values()),
    }


def performance_position(store: Store, performance_id: int) -> Record:
    """Programme length, ticket fee, and copies for a concert."""
    performance = store.get("choir_performances", performance_id)
    items = store.list(
        "choir_programme_items",
        where={"performance_id": performance_id, "status": "recorded"},
        order="position",
    )
    pieces = store.get_many("choir_pieces", [int(item["piece_id"]) for item in items])
    durations = [int(pieces[int(item["piece_id"])]["duration_seconds"]) for item in items]
    if not durations:
        raise ValidationError("performance has no programme pieces yet")
    copies_by_piece = store.group_counts(
        "choir_copy_issues",
        "piece_id",
        where={
            "piece_id": tuple(sorted(pieces)),
            "status": "recorded",
            "returned": 0,
        },
    )
    interval = bool(performance["interval"])
    return {
        "performance_id": performance_id,
        "title": performance["title"],
        "status": performance["status"],
        "pieces": len(durations),
        "programme_seconds": programme_seconds(durations, interval),
        "music_seconds": sum(durations),
        "interval": 1 if interval else 0,
        "ticket_cents": ticket_fee_cents(
            int(performance["base_ticket_cents"]), len(durations), interval
        ),
        # Per programme item, so a piece programmed twice counts
        # its issued copies twice, exactly as the per-item count did.
        "copies_issued": sum(copies_by_piece.get(str(int(item["piece_id"])), 0) for item in items),
    }


def choir_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Rehearsals, attendance, performances, and balance."""
    window = store.window(start, end)
    balance = choir_balance(store)
    return {
        "rehearsals": window.count("choir_rehearsals", "starts_at"),
        "rehearsals_by_status": store.group_counts(
            "choir_rehearsals", "status", choices=REHEARSAL_STATUSES
        ),
        "singers_by_status": store.group_counts("choir_singers", "status", choices=SINGER_STATUSES),
        "active_singers": balance["active_singers"],
        "weakest_part": balance["weakest_part"],
        "pieces_available": store.count("choir_pieces", {"status": "available"}),
        "performances": window.count("choir_performances", "starts_at"),
        "performances_by_status": store.group_counts(
            "choir_performances", "status", choices=PERFORMANCE_STATUSES
        ),
        "copies_out": store.count("choir_copy_issues", {"status": "recorded", "returned": 0}),
    }


def quote_choir(base_cents: int, pieces: int, interval: bool, piece_seconds: int) -> Record:
    """Ticket fee and programme length for a concert shape."""
    return {
        "ticket_cents": ticket_fee_cents(base_cents, pieces, interval),
        "programme_seconds": programme_seconds([piece_seconds] * pieces, interval),
    }
