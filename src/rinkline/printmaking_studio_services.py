"""Service layer for the printmaking studio: editions in progress.

Edition pricing, ink arithmetic, validators, and specs live in
``printmaking_studio_domain``; restocking, positions, and
the summary live in ``printmaking_studio_reports``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError
from rinkline.printmaking_studio_domain import (
    LOW_INK_GRAMS,
    LOW_PAPER_SHEETS,
    booking_fee_cents,
    booking_minutes,
    impression_price_cents,
    ink_grams,
    paper_sheets_needed,
    plate_life,
)
from rinkline.printmaking_studio_reports import bookings_due as bookings_due
from rinkline.printmaking_studio_reports import edition_position as edition_position
from rinkline.printmaking_studio_reports import inspect_press as inspect_press
from rinkline.printmaking_studio_reports import press_position as press_position
from rinkline.printmaking_studio_reports import printmaking_summary as printmaking_summary
from rinkline.printmaking_studio_reports import quote_printmaking as quote_printmaking
from rinkline.printmaking_studio_reports import restock_ink as restock_ink
from rinkline.printmaking_studio_reports import restock_paper as restock_paper
from rinkline.store import Record, Store


def book_press(store: Store, press_id: int, member_id: int, starts_at: str, ends_at: str) -> Record:
    """Book a press; fee follows the member tier and minutes."""
    member = store.get("print_members", member_id)
    fee = booking_fee_cents(booking_minutes(starts_at, ends_at), str(member["tier"]))
    row = store.add(
        "print_bookings",
        press_id=press_id,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
        fee_cents=fee,
    )
    return row


def check_in_booking(store: Store, booking_id: int) -> Record:
    """Check a printer in; the press moves to in use with them."""
    booking = store.get_in("print_bookings", booking_id, ("booked",), "press booking")
    with store.transaction():
        row = store.transition("print_bookings", booking_id, "checked_in")
        press = store.get("print_presses", int(booking["press_id"]))
        if press["status"] == "available":
            store.transition("print_presses", int(booking["press_id"]), "in_use")
    return row


def complete_booking(store: Store, booking_id: int) -> Record:
    """Complete a booking; the press returns to the available row."""
    booking = store.get_in("print_bookings", booking_id, ("checked_in",), "press booking")
    with store.transaction():
        row = store.transition("print_bookings", booking_id, "completed")
        press = store.get("print_presses", int(booking["press_id"]))
        if press["status"] == "in_use":
            store.transition("print_presses", int(booking["press_id"]), "available")
    return row


def cancel_booking(store: Store, booking_id: int) -> Record:
    """Cancel a press booking before check-in."""
    return store.transition("print_bookings", booking_id, "cancelled")


def open_edition(
    store: Store,
    plate_id: int,
    edition_size: int,
    artist_proofs: int,
    base_price_cents: int,
    started_at: str,
) -> Record:
    """Open an edition on a plate; the plate starts editioning."""
    plate = store.get("print_plates", plate_id)
    with store.transaction():
        row = store.add(
            "print_editions",
            plate_id=plate_id,
            edition_size=edition_size,
            artist_proofs=artist_proofs,
            base_price_cents=base_price_cents,
            started_at=started_at,
        )
        if plate["status"] == "working":
            store.transition("print_plates", plate_id, "editioning")
    row["plate_life"] = plate_life(str(plate["technique"]))
    row["paper_sheets_needed"] = paper_sheets_needed(edition_size + artist_proofs)
    return row


def close_edition(store: Store, edition_id: int) -> Record:
    """Close an edition early; the plate returns to working."""
    edition = store.get_in("print_editions", edition_id, ("open",), "edition")
    with store.transaction():
        row = store.transition("print_editions", edition_id, "closed")
        plate = store.get("print_plates", int(edition["plate_id"]))
        if plate["status"] == "editioning":
            store.transition("print_plates", int(edition["plate_id"]), "working")
    return row


def _draw_paper(store: Store, paper_lot_id: int) -> Record:
    lot = store.get("print_paper_lots", paper_lot_id)
    left = int(lot["sheets_left"]) - 1
    if left < 0:
        raise ConflictError("paper lot is out of sheets")
    row = store.patch("print_paper_lots", paper_lot_id, sheets_left=left)
    if left == 0 and lot["status"] in ("available", "low"):
        row = store.transition("print_paper_lots", paper_lot_id, "depleted")
    elif left <= LOW_PAPER_SHEETS and lot["status"] == "available":
        row = store.transition("print_paper_lots", paper_lot_id, "low")
    row["sheets_left"] = left
    return row


def _draw_ink(store: Store, ink_lot_id: int, grams: int) -> Record:
    lot = store.get("print_ink_lots", ink_lot_id)
    left = int(lot["grams_left"]) - grams
    if left < 0:
        raise ConflictError(f"ink lot holds {lot['grams_left']} g, not {grams} g")
    row = store.patch("print_ink_lots", ink_lot_id, grams_left=left)
    if left == 0 and lot["status"] in ("available", "low"):
        row = store.transition("print_ink_lots", ink_lot_id, "depleted")
    elif left <= LOW_INK_GRAMS and lot["status"] == "available":
        row = store.transition("print_ink_lots", ink_lot_id, "low")
    row["grams_left"] = left
    return row


def print_impression(
    store: Store,
    edition_id: int,
    paper_lot_id: int,
    ink_lot_id: int,
    printed_at: str,
    printer_name: str,
    quality: str,
    coverage_bp: int,
) -> Record:
    """Pull one impression; paper, ink, and numbering move together.

    The impression number is the next in sequence, a good
    impression is priced at its scarcity step, and pulling the
    edition's last good impression sells the edition out and
    exhausts a plate at the end of its technique's life.
    """
    edition = store.get("print_editions", edition_id)
    plate = store.get("print_plates", int(edition["plate_id"]))
    grams = ink_grams(int(plate["width_mm"]), int(plate["height_mm"]), coverage_bp)
    printed = store.count("print_impressions", {"edition_id": edition_id, "status": "recorded"})
    number = printed + 1
    with store.transaction():
        row = store.add(
            "print_impressions",
            edition_id=edition_id,
            paper_lot_id=paper_lot_id,
            ink_lot_id=ink_lot_id,
            impression_number=number,
            printed_at=printed_at,
            printer_name=printer_name,
            quality=quality,
            coverage_bp=coverage_bp,
            ink_grams=grams,
        )
        paper = _draw_paper(store, paper_lot_id)
        ink = _draw_ink(store, ink_lot_id, grams)
        good = store.count(
            "print_impressions",
            {"edition_id": edition_id, "quality": "good", "status": "recorded"},
        )
        if quality == "good" and good >= int(edition["edition_size"]):
            store.transition("print_editions", edition_id, "sold_out")
            row["edition_status"] = "sold_out"
            if number >= plate_life(str(plate["technique"])):
                store.transition("print_plates", int(plate["id"]), "exhausted")
    row["sheets_left"] = paper["sheets_left"]
    row["ink_grams_left"] = ink["grams_left"]
    # Price steps by good-impression ordinal; proofs and spoiled
    # pulls consume paper and ink but never move the price.
    good_ordinal = store.count(
        "print_impressions",
        {"edition_id": edition_id, "quality": "good", "status": "recorded"},
    )
    row["price_cents"] = (
        impression_price_cents(
            int(edition["base_price_cents"]), good_ordinal, int(edition["edition_size"])
        )
        if quality == "good"
        else None
    )
    return row
