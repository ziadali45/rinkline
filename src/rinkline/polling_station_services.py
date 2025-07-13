"""Service layer for polling_station: specs, pure rules, and domain logic.

Split from ``polling_station`` (polling station hire: the lobby as a place to vote) so the
declarative and transactional half reads separately from the CLI
wiring; ``polling_station`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

MIN_POLL_HOURS = 8
MAX_POLL_HOURS = 18
MAX_BOOTHS = 40
MAX_ELECTORATE = 20_000
LATE_CLEAR_CENTS_PER_HOUR = 7_500
REQUIRED_CHECKS = ("step_free", "lowered_booth", "large_print", "hearing_loop", "lighting")
STATION_STATUSES = ("booked", "open", "closed", "cleared", "cancelled")
BOX_STATUSES = ("sealed", "in_custody", "at_count")
CHECK_RESULTS = ("pass", "fail")


def turnout_basis_points(voters: int, electorate: int) -> int:
    """Turnout as exact basis points of the registered electorate."""
    if electorate <= 0:
        raise ValidationError("electorate must be positive")
    if not 0 <= voters <= electorate:
        raise ValidationError("voters cannot pass the registered electorate")
    return voters * 10_000 // electorate


def late_clear_cents(clear_by: str, cleared_at: str) -> int:
    """Per started hour the hall is handed back after clear-by."""
    due = parse_ts(clear_by, "clear_by")
    cleared = parse_ts(cleared_at, "cleared_at")
    if cleared <= due:
        return 0
    seconds = int((cleared - due).total_seconds())
    return -(-seconds // 3600) * LATE_CLEAR_CENTS_PER_HOUR


def booth_shortfall(required: int, delivered: int) -> int:
    """Booths still missing before the station may open."""
    if required <= 0 or delivered < 0:
        raise ValidationError("required booths must be positive, delivered not negative")
    return max(0, required - delivered)


def _check_station(_store: Store, values: Record) -> None:
    opens = parse_ts(str(values["opens_at"]), "opens_at")
    closes = parse_ts(str(values["closes_at"]), "closes_at")
    clear_by = parse_ts(str(values["clear_by"]), "clear_by")
    hours = (closes - opens).total_seconds() / 3600
    if hours < MIN_POLL_HOURS:
        raise ValidationError(f"a poll runs at least {MIN_POLL_HOURS} hours")
    if hours > MAX_POLL_HOURS:
        raise ValidationError(f"a poll runs at most {MAX_POLL_HOURS} hours")
    if opens.date() != closes.date():
        raise ValidationError("the poll window must sit inside one calendar day")
    if clear_by <= closes:
        raise ValidationError("clear_by must sit after the poll closes")


def _check_box(store: Store, values: Record) -> None:
    station = store.get("polling_stations", int(values["station_id"]))
    if station["status"] in ("cleared", "cancelled"):
        raise ConflictError(f"station #{station['id']} is {station['status']}")
    for other in store.list("ballot_boxes", where={"station_id": station["id"]}):
        if other["seal_number"] == values["seal_number"] and other["id"] != values.get("id"):
            raise ConflictError(f"seal {values['seal_number']!r} is already checked in here")


STATION_SPEC = spec(
    "polling_stations",
    election_name=text(max_length=100),
    returning_officer_email=email(),
    opens_at=stamp(),
    closes_at=stamp(),
    clear_by=stamp(),
    booths_required=count(minimum=1, maximum=MAX_BOOTHS),
    booths_delivered=count(maximum=MAX_BOOTHS, default=0),
    electorate=count(minimum=1, maximum=MAX_ELECTORATE),
    fee_cents=count(minimum=1, maximum=10_000_000),
    paid_cents=count(maximum=10_000_000, default=0),
    status=status("booked", STATION_STATUSES),
    transitions={
        "booked": ("open", "cancelled"),
        "open": ("closed",),
        "closed": ("cleared",),
    },
    validate=_check_station,
)

CHECK_SPEC = recorded_spec(
    "polling_checks",
    station_id=ref(),
    check_kind=text(choices=REQUIRED_CHECKS),
    result=text(choices=CHECK_RESULTS),
    checked_at=stamp(),
    checker_name=text(max_length=80),
)

BOX_SPEC = spec(
    "ballot_boxes",
    station_id=ref(),
    seal_number=text(max_length=40),
    holder_name=text(max_length=80),
    status=status("sealed", BOX_STATUSES),
    transitions={"sealed": ("in_custody", "at_count"), "in_custody": ("at_count",)},
    validate=_check_box,
)

CUSTODY_SPEC = recorded_spec(
    "ballot_custody",
    box_id=ref(),
    from_name=text(max_length=80),
    to_name=text(max_length=80),
    seal_number=text(max_length=40),
    moved_at=stamp(),
)

TALLY_SPEC = recorded_spec(
    "polling_tallies",
    station_id=ref(),
    hour_ending_at=stamp(),
    voters=count(maximum=MAX_ELECTORATE),
    teller_name=text(max_length=80),
)

SPECS = specs_of(STATION_SPEC, CHECK_SPEC, BOX_SPEC, CUSTODY_SPEC, TALLY_SPEC)


def _passed_checks(store: Store, station_id: int) -> set[str]:
    latest: dict[str, str] = {}
    for row in store.list(
        "polling_checks", where={"station_id": station_id, "status": "recorded"}, order="id"
    ):
        latest[str(row["check_kind"])] = str(row["result"])
    return {kind for kind, result in latest.items() if result == "pass"}


def open_station(store: Store, station_id: int, at: str) -> Record:
    """Open only with booths delivered and every access check passed."""
    station = store.get_in("polling_stations", station_id, ("booked",), "station")
    short = booth_shortfall(int(station["booths_required"]), int(station["booths_delivered"]))
    if short:
        raise ConflictError(f"{short} booth(s) still missing; the station cannot open")
    missing = [kind for kind in REQUIRED_CHECKS if kind not in _passed_checks(store, station_id)]
    if missing:
        raise ConflictError(f"access checks not passed: {', '.join(missing)}")
    if parse_ts(at, "at") > parse_ts(str(station["opens_at"]), "opens_at"):
        raise ConflictError(f"the poll was due to open at {station['opens_at']}")
    return store.transition("polling_stations", station_id, "open")


def deliver_booths(store: Store, station_id: int, booths_delivered: int) -> Record:
    """Record booths delivered; never past twice the requirement."""
    station = store.get_in("polling_stations", station_id, ("booked",), "station")
    if booths_delivered > int(station["booths_required"]) * 2:
        raise ValidationError("delivered booths cannot pass twice the requirement")
    return store.patch("polling_stations", station_id, booths_delivered=booths_delivered)


def move_box(
    store: Store, box_id: int, from_name: str, to_name: str, seal_number: str, moved_at: str
) -> Record:
    """Hand a sealed box over; holder and seal must match the record."""
    box = store.get_in("ballot_boxes", box_id, ("sealed", "in_custody"), "ballot box")
    if str(box["holder_name"]) != from_name:
        raise ConflictError(f"box is held by {box['holder_name']!r}, not {from_name!r}")
    if str(box["seal_number"]) != seal_number:
        raise ValidationError(
            f"seal mismatch: recorded {box['seal_number']!r}, presented {seal_number!r}"
        )
    if from_name == to_name:
        raise ValidationError("custody must move to a different named person")
    row = store.add(
        "ballot_custody",
        box_id=box_id,
        from_name=from_name,
        to_name=to_name,
        seal_number=seal_number,
        moved_at=moved_at,
    )
    if box["status"] == "sealed":
        store.transition("ballot_boxes", box_id, "in_custody", {"holder_name": to_name})
    else:
        store.patch("ballot_boxes", box_id, holder_name=to_name)
    return row


def send_to_count(store: Store, box_id: int, from_name: str, seal_number: str, at: str) -> Record:
    """Send a box to the count through the same custody discipline."""
    move_box(store, box_id, from_name, "count", seal_number, at)
    return store.transition("ballot_boxes", box_id, "at_count")


def record_tally(
    store: Store, station_id: int, hour_ending_at: str, voters: int, teller: str
) -> Record:
    """Tally one hour's voters; the running total caps at electorate."""
    station = store.get_in("polling_stations", station_id, ("open", "closed"), "station")
    already = store.sum_field(
        "polling_tallies", "voters", {"station_id": station_id, "status": "recorded"}
    )
    turnout_basis_points(already + voters, int(station["electorate"]))
    return store.add(
        "polling_tallies",
        station_id=station_id,
        hour_ending_at=hour_ending_at,
        voters=voters,
        teller_name=teller,
    )


def station_position(store: Store, station_id: int) -> Record:
    """Turnout, booths, checks, boxes, and fee position for a station."""
    station = store.get("polling_stations", station_id)
    voters = store.sum_field(
        "polling_tallies", "voters", {"station_id": station_id, "status": "recorded"}
    )
    boxes = store.list("ballot_boxes", where={"station_id": station_id})
    return {
        "station_id": station_id,
        "status": station["status"],
        "booth_shortfall": booth_shortfall(
            int(station["booths_required"]), int(station["booths_delivered"])
        ),
        "checks_passed": sorted(_passed_checks(store, station_id)),
        "checks_missing": [
            kind for kind in REQUIRED_CHECKS if kind not in _passed_checks(store, station_id)
        ],
        "boxes": len(boxes),
        "boxes_at_count": sum(1 for row in boxes if row["status"] == "at_count"),
        "voters": voters,
        "turnout_basis_points": turnout_basis_points(voters, int(station["electorate"])),
        "fee_cents": station["fee_cents"],
        "paid_cents": station["paid_cents"],
        "fee_outstanding_cents": int(station["fee_cents"]) - int(station["paid_cents"]),
    }


def close_station(store: Store, station_id: int, at: str) -> Record:
    """Close after the window, with every box already at the count."""
    station = store.get_in("polling_stations", station_id, ("open",), "station")
    if parse_ts(at, "at") < parse_ts(str(station["closes_at"]), "closes_at"):
        raise ConflictError(f"the poll closes at {station['closes_at']}")
    waiting = [
        row["seal_number"]
        for row in store.list("ballot_boxes", where={"station_id": station_id})
        if row["status"] != "at_count"
    ]
    if waiting:
        raise ConflictError(f"boxes not yet at the count: {', '.join(map(str, waiting))}")
    return store.transition("polling_stations", station_id, "closed")


def clear_station(store: Store, station_id: int, cleared_at: str, paid_cents: int) -> Record:
    """Clear the hall; fee plus late charge must be paid exactly."""
    station = store.get_in("polling_stations", station_id, ("closed",), "station")
    late = late_clear_cents(str(station["clear_by"]), cleared_at)
    due = int(station["fee_cents"]) + late - int(station["paid_cents"])
    if paid_cents != due:
        raise ValidationError(f"clearing needs exactly {due} cents (late charge {late})")
    updated = store.transition(
        "polling_stations",
        station_id,
        "cleared",
        {"paid_cents": int(station["paid_cents"]) + paid_cents},
    )
    updated["late_clear_cents"] = late
    return updated


def polling_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Stations, turnout, custody moves, and fees over a window."""
    w = store.window(start, end)
    stations = w.rows("polling_stations", "opens_at")
    voters = w.total("polling_tallies", "voters", "hour_ending_at")
    electorate = sum(int(row["electorate"]) for row in stations)
    return {
        "stations": len(stations),
        "stations_by_status": w.groups("polling_stations", "status", STATION_STATUSES),
        "voters": voters,
        "turnout_basis_points": turnout_basis_points(voters, electorate) if electorate else 0,
        "custody_moves": w.count("ballot_custody", "moved_at"),
        "checks_failed": w.count("polling_checks", "checked_at", result="fail"),
        "fees_cents": sum(int(row["fee_cents"]) for row in stations),
        "paid_cents": sum(int(row["paid_cents"]) for row in stations),
    }
