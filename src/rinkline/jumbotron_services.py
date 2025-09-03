"""Service layer for jumbotron: specs, pure rules, domain logic.

Split from ``jumbotron`` so the declarative and transactional
half reads separately from the CLI wiring; ``jumbotron``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import watts_from_kw as watts_from_kw

CONTENT_KINDS = ("score", "replay", "sponsor", "notice", "ceremony")
SHOW_STATUSES = ("scheduled", "played", "cancelled")
FAULT_KINDS = ("dead_pixels", "colour_shift", "flicker", "dark_panel", "other")
MIN_BRIGHTNESS_NITS = 800
MAX_BRIGHTNESS_NITS = 6_000
DEAD_PIXEL_FLOOR_BASIS_POINTS = 50
SPONSOR_CAP_BASIS_POINTS = 2_500
CALIBRATION_VALID_DAYS = 180
MAX_SPOT_SECONDS = 120


def panel_pixels(width_px: int, height_px: int) -> int:
    """Exact pixel count of one panel face."""
    if width_px < 1 or height_px < 1:
        raise ValidationError("panel dimensions must be positive")
    return width_px * height_px


def dead_pixel_basis_points(dead_pixels: int, total_pixels: int) -> int:
    """Dead share of a panel in basis points, exact integer maths."""
    if total_pixels < 1:
        raise ValidationError("total_pixels must be positive")
    if dead_pixels < 0 or dead_pixels > total_pixels:
        raise ValidationError("dead_pixels must sit inside the panel")
    return dead_pixels * 10_000 // total_pixels


def sponsor_seconds_cap(show_seconds: int) -> int:
    """Sponsor seconds allowed in a show, a quarter of its length."""
    if show_seconds < 1:
        raise ValidationError("show_seconds must be positive")
    return show_seconds * SPONSOR_CAP_BASIS_POINTS // 10_000


def spot_price_cents(rate_cents_per_second: int, seconds: int) -> int:
    """Exact sponsor spot money; no float ever touches the rate."""
    if rate_cents_per_second < 1:
        raise ValidationError("rate_cents_per_second must be positive")
    if not 1 <= seconds <= MAX_SPOT_SECONDS:
        raise ValidationError(f"a sponsor spot runs 1-{MAX_SPOT_SECONDS} seconds: {seconds}")
    return rate_cents_per_second * seconds


def calibration_valid_until(calibrated_at: str) -> str:
    """Last date a colour calibration covers, exact days after it."""
    moment = parse_ts(calibrated_at, "calibrated_at") + timedelta(days=CALIBRATION_VALID_DAYS)
    return format_ts(moment)


def _board(store: Store, board_id: int) -> Record:
    return store.get("jumbotron_boards", board_id)


def _check_board(_store: Store, values: Record) -> None:
    panel_pixels(int(values["width_px"]), int(values["height_px"]))
    if not MIN_BRIGHTNESS_NITS <= int(values["brightness_nits"]) <= MAX_BRIGHTNESS_NITS:
        raise ValidationError(
            f"brightness_nits must be {MIN_BRIGHTNESS_NITS}-{MAX_BRIGHTNESS_NITS} "
            "for a lit rink bowl"
        )


def _check_show(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "jumbotron show")
    if not creating(values):
        return
    board = _board(store, int(values["board_id"]))
    if board["status"] != "in_service":
        raise ConflictError(f"board {board['label']!r} is {board['status']}")
    if ends > parse_ts(calibration_valid_until(str(board["calibrated_at"]))):
        raise ConflictError(
            f"board {board['label']!r} calibration lapses "
            f"{calibration_valid_until(str(board['calibrated_at']))}, before this show ends"
        )
    clash = store.overlapping(
        "jumbotron_shows",
        starts,
        ends,
        where={"board_id": board["id"]},
        skip_statuses=("cancelled",),
    )
    if clash is not None:
        raise ConflictError(f"board {board['label']!r} already plays show #{clash['id']} then")


def _sponsor_seconds(store: Store, show_id: int) -> int:
    return store.sum_field(
        "jumbotron_spots",
        "seconds",
        {"show_id": show_id, "kind": "sponsor", "status": "scheduled"},
    )


def _check_spot(store: Store, values: Record) -> None:
    show = store.get("jumbotron_shows", int(values["show_id"]))
    expected = spot_price_cents(int(values["rate_cents_per_second"]), int(values["seconds"]))
    if int(values["price_cents"]) != expected:
        raise ValidationError(f"price_cents must be the computed {expected}")
    if not creating(values):
        return
    if show["status"] != "scheduled":
        raise ConflictError(f"show {show['title']!r} is {show['status']}")
    if values["kind"] == "sponsor":
        show_seconds = int(
            (parse_ts(str(show["ends_at"])) - parse_ts(str(show["starts_at"]))).total_seconds()
        )
        used = _sponsor_seconds(store, int(show["id"])) + int(values["seconds"])
        cap = sponsor_seconds_cap(show_seconds)
        if used > cap:
            raise ConflictError(
                f"sponsor spots would take {used} seconds; the cap for this show is {cap}"
            )


def _check_fault(store: Store, values: Record) -> None:
    board = _board(store, int(values["board_id"]))
    total = panel_pixels(int(board["width_px"]), int(board["height_px"]))
    share = dead_pixel_basis_points(int(values["dead_pixels"]), total)
    expected = 1 if share > DEAD_PIXEL_FLOOR_BASIS_POINTS else 0
    if int(values["sidelines_board"]) != expected:
        raise ValidationError(
            f"sidelines_board must be the computed {expected}; dead pixels are "
            f"{share} basis points of the panel"
        )


def _check_reading(store: Store, values: Record) -> None:
    board = _board(store, int(values["board_id"]))
    expected = (
        1
        if MIN_BRIGHTNESS_NITS <= int(values["brightness_nits"]) <= int(board["brightness_nits"])
        else 0
    )
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; the board is rated "
            f"{board['brightness_nits']} nits"
        )


BOARD_SPEC = spec(
    "jumbotron_boards",
    label=text(max_length=40),
    width_px=count(minimum=1, maximum=20_000),
    height_px=count(minimum=1, maximum=20_000),
    pitch_tenths_mm=count(minimum=1, maximum=200),
    brightness_nits=count(minimum=1, maximum=20_000),
    power_watts=count(minimum=1, maximum=200_000),
    calibrated_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("label",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_board,
)

SHOW_SPEC = spec(
    "jumbotron_shows",
    board_id=ref(),
    title=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("scheduled", SHOW_STATUSES),
    transitions={"scheduled": ("played", "cancelled")},
    validate=_check_show,
)

SPOT_SPEC = spec(
    "jumbotron_spots",
    show_id=ref(),
    kind=text(choices=CONTENT_KINDS),
    sponsor_name=text(required=False, default=""),
    sponsor_email=email("sponsor_email", required=False),
    seconds=count(minimum=1, maximum=MAX_SPOT_SECONDS),
    rate_cents_per_second=money(),
    price_cents=money(),
    status=status("scheduled", ("scheduled", "played", "cancelled")),
    transitions={"scheduled": ("played", "cancelled")},
    validate=_check_spot,
)

FAULT_SPEC = spec(
    "jumbotron_faults",
    board_id=ref(),
    kind=text(choices=FAULT_KINDS),
    dead_pixels=count(maximum=100_000_000),
    sidelines_board=flag(),
    reported_at=stamp(),
    reported_by=text(),
    status=status("open", ("open", "repaired", "written_off")),
    transitions={"open": ("repaired", "written_off")},
    validate=_check_fault,
)

READING_SPEC = recorded_spec(
    "jumbotron_readings",
    board_id=ref(),
    read_at=stamp(),
    brightness_nits=count(maximum=20_000),
    passed=flag(),
    reader_name=text(),
    validate=_check_reading,
)

SPECS = specs_of(BOARD_SPEC, SHOW_SPEC, SPOT_SPEC, FAULT_SPEC, READING_SPEC)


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
