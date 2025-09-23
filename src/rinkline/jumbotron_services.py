"""Service layer for jumbotron: transactional domain logic.

Constants, pure rules, validators, and specs live in
``jumbotron_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.jumbotron_domain import BOARD_SPEC as BOARD_SPEC
from rinkline.jumbotron_domain import CALIBRATION_VALID_DAYS as CALIBRATION_VALID_DAYS
from rinkline.jumbotron_domain import CONTENT_KINDS as CONTENT_KINDS
from rinkline.jumbotron_domain import DEAD_PIXEL_FLOOR_BASIS_POINTS as DEAD_PIXEL_FLOOR_BASIS_POINTS
from rinkline.jumbotron_domain import FAULT_KINDS as FAULT_KINDS
from rinkline.jumbotron_domain import FAULT_SPEC as FAULT_SPEC
from rinkline.jumbotron_domain import MAX_BRIGHTNESS_NITS as MAX_BRIGHTNESS_NITS
from rinkline.jumbotron_domain import MAX_SPOT_SECONDS as MAX_SPOT_SECONDS
from rinkline.jumbotron_domain import MIN_BRIGHTNESS_NITS as MIN_BRIGHTNESS_NITS
from rinkline.jumbotron_domain import READING_SPEC as READING_SPEC
from rinkline.jumbotron_domain import SHOW_SPEC as SHOW_SPEC
from rinkline.jumbotron_domain import SHOW_STATUSES as SHOW_STATUSES
from rinkline.jumbotron_domain import SPECS as SPECS
from rinkline.jumbotron_domain import SPONSOR_CAP_BASIS_POINTS as SPONSOR_CAP_BASIS_POINTS
from rinkline.jumbotron_domain import SPOT_SPEC as SPOT_SPEC
from rinkline.jumbotron_domain import (
    _board,
    _sponsor_seconds,
)
from rinkline.jumbotron_domain import calibration_valid_until as calibration_valid_until
from rinkline.jumbotron_domain import dead_pixel_basis_points as dead_pixel_basis_points
from rinkline.jumbotron_domain import panel_pixels as panel_pixels
from rinkline.jumbotron_domain import sponsor_seconds_cap as sponsor_seconds_cap
from rinkline.jumbotron_domain import spot_price_cents as spot_price_cents
from rinkline.store import Record, Store
from rinkline.units import watts_from_kw as watts_from_kw


def book_spot(
    store: Store,
    show_id: int,
    kind: str,
    sponsor_name: str,
    sponsor_email: str,
    seconds: int,
    rate_cents_per_second: int,
) -> Record:
    """Book a content spot; price and sponsor cap are computed."""
    row = store.add(
        "jumbotron_spots",
        show_id=show_id,
        kind=kind,
        sponsor_name=sponsor_name,
        sponsor_email=sponsor_email,
        seconds=seconds,
        rate_cents_per_second=rate_cents_per_second,
        price_cents=spot_price_cents(rate_cents_per_second, seconds),
    )
    row["sponsor_seconds_used"] = _sponsor_seconds(store, show_id)
    return row


def report_fault(
    store: Store,
    board_id: int,
    kind: str,
    dead_pixels: int,
    reported_at: str,
    reported_by: str,
) -> Record:
    """Report a fault; a dead-pixel share past the floor sidelines."""
    board = _board(store, board_id)
    total = panel_pixels(int(board["width_px"]), int(board["height_px"]))
    share = dead_pixel_basis_points(dead_pixels, total)
    sidelines = 1 if share > DEAD_PIXEL_FLOOR_BASIS_POINTS else 0
    with store.transaction():
        row = store.add(
            "jumbotron_faults",
            board_id=board_id,
            kind=kind,
            dead_pixels=dead_pixels,
            sidelines_board=sidelines,
            reported_at=reported_at,
            reported_by=reported_by,
        )
        if sidelines and board["status"] == "in_service":
            store.transition("jumbotron_boards", board_id, "out_of_service")
    row["dead_pixel_basis_points"] = share
    return row


def record_reading(
    store: Store, board_id: int, read_at: str, brightness_nits: int, reader_name: str
) -> Record:
    """Record a brightness reading; the verdict is computed."""
    board = _board(store, board_id)
    passed = 1 if MIN_BRIGHTNESS_NITS <= brightness_nits <= int(board["brightness_nits"]) else 0
    return store.add(
        "jumbotron_readings",
        board_id=board_id,
        read_at=read_at,
        brightness_nits=brightness_nits,
        passed=passed,
        reader_name=reader_name,
    )


def calibration_due_list(store: Store, at: datetime) -> list[Record]:
    """Boards whose calibration has lapsed at an explicit date."""
    rows: list[Record] = []
    for board in store.list("jumbotron_boards", where={"status": "in_service"}, order="label"):
        due = calibration_valid_until(str(board["calibrated_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "label": board["label"],
                    "calibrated_at": board["calibrated_at"],
                    "valid_until": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def board_position(store: Store, board_id: int) -> Record:
    """Shows, sponsor money, faults, and readings for one board."""
    board = _board(store, board_id)
    shows = store.list("jumbotron_shows", where={"board_id": board_id})
    show_ids = [int(show["id"]) for show in shows]
    sponsor_cents = 0
    sponsor_seconds = 0
    if show_ids:
        sponsor_cents = store.sum_field(
            "jumbotron_spots",
            "price_cents",
            {"show_id": tuple(show_ids), "kind": "sponsor", "status": ("scheduled", "played")},
        )
        sponsor_seconds = store.sum_field(
            "jumbotron_spots",
            "seconds",
            {"show_id": tuple(show_ids), "kind": "sponsor", "status": ("scheduled", "played")},
        )
    return {
        "board_id": board_id,
        "label": board["label"],
        "status": board["status"],
        "pixels": panel_pixels(int(board["width_px"]), int(board["height_px"])),
        "calibration_valid_until": calibration_valid_until(str(board["calibrated_at"])),
        "shows": len(shows),
        "shows_by_status": store.group_counts(
            "jumbotron_shows", "status", where={"board_id": board_id}, choices=SHOW_STATUSES
        ),
        "sponsor_seconds": sponsor_seconds,
        "sponsor_cents": sponsor_cents,
        "faults_open": store.count("jumbotron_faults", {"board_id": board_id, "status": "open"}),
        "readings": store.count("jumbotron_readings", {"board_id": board_id, "status": "recorded"}),
        "readings_passed": store.count(
            "jumbotron_readings",
            {"board_id": board_id, "status": "recorded", "passed": 1},
        ),
    }


def jumbotron_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Shows, sponsor seconds and money, and faults over a window."""
    window = store.window(start, end)
    return {
        "shows": window.count("jumbotron_shows", "starts_at"),
        "shows_by_status": window.groups("jumbotron_shows", "status", SHOW_STATUSES, "starts_at"),
        "spots_by_kind": store.group_counts("jumbotron_spots", "kind", choices=CONTENT_KINDS),
        "sponsor_cents": store.sum_field(
            "jumbotron_spots",
            "price_cents",
            {"kind": "sponsor", "status": ("scheduled", "played")},
        ),
        "faults": window.count("jumbotron_faults", "reported_at"),
        "faults_open": store.count("jumbotron_faults", {"status": "open"}),
        "readings_passed": window.count(
            "jumbotron_readings", "read_at", status="recorded", passed=1
        ),
    }


def quote_spot(rate_cents_per_second: int, seconds: int, show_seconds: int) -> Record:
    """Spot money and the sponsor cap for a show (viewer-safe)."""
    return {
        "seconds": seconds,
        "price_cents": spot_price_cents(rate_cents_per_second, seconds),
        "sponsor_cap_seconds": sponsor_seconds_cap(show_seconds),
        "within_cap": seconds <= sponsor_seconds_cap(show_seconds),
    }
