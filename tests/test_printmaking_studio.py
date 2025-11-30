"""Printmaking studio: edition pricing, plate life, stock draw-down."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import printmaking_studio as printing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _press(store: Store) -> Record:
    return store.create(
        "print_presses",
        {
            "code": "PRESS-1",
            "name": "Etching press one",
            "kind": "etching",
            "bed_width_mm": 800,
            "bed_length_mm": 1_200,
        },
    )


def _member(store: Store, tier: str = "member") -> Record:
    return store.create(
        "print_members",
        {
            "name": "Printer Priya",
            "email": "priya@example.org",
            "tier": tier,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def _plate(store: Store, member_id: int, technique: str = "drypoint") -> Record:
    return store.create(
        "print_plates",
        {
            "member_id": member_id,
            "title": "Winter Rink",
            "technique": technique,
            "width_mm": 300,
            "height_mm": 200,
        },
    )


def _paper(store: Store, sheets: int = 50, width: int = 500, height: int = 400) -> Record:
    return store.create(
        "print_paper_lots",
        {
            "code": "PAPER-1",
            "paper_name": "Somerset satin",
            "sheets_total": sheets,
            "sheets_left": sheets,
            "sheet_width_mm": width,
            "sheet_height_mm": height,
            "price_cents_per_sheet": 250,
        },
    )


def _ink(store: Store, grams: int = 1_000) -> Record:
    return store.create(
        "print_ink_lots",
        {
            "code": "INK-1",
            "colour": "carbon black",
            "grams_total": grams,
            "grams_left": grams,
            "price_cents_per_100g": 900,
        },
    )


def test_pricing_ink_and_paper_arithmetic_exact() -> None:
    assert printing.impression_price_cents(10_000, 1, 10) == 10_000
    assert printing.impression_price_cents(10_000, 5, 10) == 10_000
    assert printing.impression_price_cents(10_000, 6, 10) == 10_500
    assert printing.impression_price_cents(10_000, 10, 10) == 12_500
    assert printing.ink_grams(1_000, 1_000, 10_000) == 12
    assert printing.ink_grams(300, 200, 5_000) == 1
    assert printing.ink_grams(300, 200, 0) == 0
    assert printing.paper_sheets_needed(20) == 22
    assert printing.paper_sheets_needed(3) == 4
    assert printing.sheet_fits_plate(400, 300, 300, 200) is True
    assert printing.sheet_fits_plate(399, 300, 300, 200) is False
    assert printing.plate_life("drypoint") == 30
    assert printing.booking_fee_cents(120, "member") == 1_400
    assert printing.booking_fee_cents(90, "student") == 525
    quote = printing.quote_printmaking(10, 10_000, 300, 200, 5_000)
    assert quote["paper_sheets_needed"] == 11
    assert quote["last_price_cents"] == 12_500
    assert quote["ink_grams_total"] == 10
    with pytest.raises(ValidationError, match="inside the edition"):
        printing.impression_price_cents(10_000, 11, 10)


def test_edition_printed_to_sold_out(store: Store) -> None:
    member = _member(store)
    plate = _plate(store, int(member["id"]))
    paper = _paper(store)
    ink = _ink(store)
    edition = printing.open_edition(store, int(plate["id"]), 3, 1, 10_000, "2027-01-10T09:00:00Z")
    assert edition["plate_life"] == 30
    assert edition["paper_sheets_needed"] == 5
    assert store.get("print_plates", int(plate["id"]))["status"] == "editioning"
    proof = printing.print_impression(
        store,
        int(edition["id"]),
        int(paper["id"]),
        int(ink["id"]),
        "2027-01-10T10:00:00Z",
        "Printer Priya",
        "proof",
        5_000,
    )
    assert proof["impression_number"] == 1
    assert proof["price_cents"] is None
    assert proof["sheets_left"] == 49
    prices = []
    for hour in (11, 12, 13):
        row = printing.print_impression(
            store,
            int(edition["id"]),
            int(paper["id"]),
            int(ink["id"]),
            f"2027-01-10T{hour}:00:00Z",
            "Printer Priya",
            "good",
            5_000,
        )
        prices.append(row["price_cents"])
    assert prices == [10_000, 10_500, 12_500]
    assert row["edition_status"] == "sold_out"
    position = printing.edition_position(store, int(edition["id"]))
    assert (position["good"], position["proofs"], position["remaining_good"]) == (3, 1, 0)
    assert position["revenue_cents"] == 33_000
    assert position["next_price_cents"] is None
    assert position["ink_grams_used"] == 4
    with pytest.raises(ConflictError, match="edition is sold_out"):
        printing.print_impression(
            store,
            int(edition["id"]),
            int(paper["id"]),
            int(ink["id"]),
            "2027-01-10T14:00:00Z",
            "Printer Priya",
            "good",
            5_000,
        )


def test_edition_and_impression_refusals(store: Store) -> None:
    member = _member(store)
    plate = _plate(store, int(member["id"]))
    with pytest.raises(ValidationError, match="exceeds the plate"):
        printing.open_edition(store, int(plate["id"]), 29, 2, 10_000, "2027-01-10T09:00:00Z")
    edition = printing.open_edition(store, int(plate["id"]), 5, 0, 10_000, "2027-01-10T09:00:00Z")
    small_paper = _paper(store, width=350, height=400)
    ink = _ink(store)
    with pytest.raises(ValidationError, match="handling margin"):
        printing.print_impression(
            store,
            int(edition["id"]),
            int(small_paper["id"]),
            int(ink["id"]),
            "2027-01-10T10:00:00Z",
            "Printer Priya",
            "good",
            5_000,
        )
    closed = printing.close_edition(store, int(edition["id"]))
    assert closed["status"] == "closed"
    assert store.get("print_plates", int(plate["id"]))["status"] == "working"


def test_booking_inspection_and_restock(store: Store) -> None:
    press = _press(store)
    member = _member(store, tier="student")
    booking = printing.book_press(
        store,
        int(press["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    assert booking["fee_cents"] == 700
    with pytest.raises(ConflictError, match="press already booked"):
        printing.book_press(
            store,
            int(press["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    printing.check_in_booking(store, int(booking["id"]))
    assert store.get("print_presses", int(press["id"]))["status"] == "in_use"
    printing.complete_booking(store, int(booking["id"]))
    assert store.get("print_presses", int(press["id"]))["status"] == "available"
    failed = printing.inspect_press(
        store, int(press["id"]), "2027-01-11T09:00:00Z", "Checker Cal", 6_000
    )
    assert (failed["passed"], failed["press_status"]) == (0, "under_repair")
    passed = printing.inspect_press(
        store, int(press["id"]), "2027-01-11T10:00:00Z", "Checker Cal", 9_000
    )
    assert (passed["passed"], passed["press_status"]) == (1, "available")
    paper = _paper(store, sheets=12)
    store.patch("print_paper_lots", int(paper["id"]), sheets_left=5)
    restocked = printing.restock_paper(store, int(paper["id"]), 7)
    assert restocked["sheets_left"] == 12
    with pytest.raises(ConflictError, match="exceeds the lot"):
        printing.restock_paper(store, int(paper["id"]), 1)
    position = printing.press_position(store, int(press["id"]))
    assert position["booking_fees_cents"] == 700
    assert position["inspections_passed"] == 1


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    press = _press(store)
    member = _member(store)
    booking = printing.book_press(
        store,
        int(press["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "printmaking catalogue")
    require_permission(viewer, "printmaking quote")
    require_permission(operator, "printmaking impression")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "printmaking impression")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "printmaking members")
    require_permission(ctx_factory("manager").actor, "printmaking summary")
    summary = printing.printmaking_summary(store, JAN, MAR)
    assert summary["presses_by_kind"]["etching"] == 1
    assert summary["bookings"] == 1
    due = printing.bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = printing.print_quote(
        ctx_factory("viewer"),
        {
            "edition_size": "10",
            "base_price_cents": "10000",
            "width_mm": "300",
            "height_mm": "200",
            "coverage_bp": "5000",
        },
    )
    assert quote["last_price_cents"] == 12_500
    presses = printing.print_presses(ctx_factory("manager"), {"kind": "etching"})
    assert len(presses) == 1
