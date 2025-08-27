"""Domain layer for esports_arena: constants, pure rules, validators, specs.

Split from ``esports_arena_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``esports_arena_services`` re-exports
these names for existing callers, and ``esports_arena`` wires the CLI.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of

STATION_KINDS = ("pc", "console", "vr", "sim_rig")
MIN_BOOKING_MINUTES = 30
MAX_BOOKING_MINUTES = 480
CIRCUIT_CAP_WATTS = 7_200
PRIZE_SHARE_BASIS_POINTS = {1: 5_000, 2: 3_000, 3: 2_000}
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")


def mbps_from_gbps(gigabits: Decimal) -> int:
    """Whole megabits from a Decimal gigabit rate, fractions refused."""
    megabits = gigabits * 1_000
    if megabits != megabits.to_integral_value():
        raise ValidationError(f"rate {gigabits} Gbps is not a whole number of megabits")
    if megabits <= 0:
        raise ValidationError("rate must be positive")
    return int(megabits)


def fee_cents(hourly_cents: int, minutes: int) -> int:
    """Exact fee in half-hour blocks; the hourly rate must split evenly."""
    if hourly_cents < 1 or hourly_cents % 2:
        raise ValidationError("hourly_cents must be a positive even number of cents")
    if not MIN_BOOKING_MINUTES <= minutes <= MAX_BOOKING_MINUTES:
        raise ValidationError(
            f"a station booking runs {MIN_BOOKING_MINUTES}-{MAX_BOOKING_MINUTES} minutes"
        )
    if minutes % 30:
        raise ValidationError("station bookings run in whole half hours")
    return minutes // 30 * (hourly_cents // 2)


def refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at a day's notice, half at two hours."""
    if fee < 0:
        raise ValidationError("fee must not be negative")
    notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=1):
        return fee
    if notice >= timedelta(hours=2):
        return fee // 2
    return 0


def prize_cents(pool_cents: int, place: int) -> int:
    """Exact prize share of the entry pool in basis points by place."""
    if pool_cents < 0:
        raise ValidationError("pool_cents must not be negative")
    try:
        share = PRIZE_SHARE_BASIS_POINTS[place]
    except KeyError:
        raise ValidationError(f"only places 1-3 take a prize share: {place}") from None
    return pool_cents * share // 10_000


def circuit_load_basis_points(watts: int) -> int:
    """Load against the arena circuit cap in basis points."""
    if watts < 0:
        raise ValidationError("watts must not be negative")
    return watts * 10_000 // CIRCUIT_CAP_WATTS


def _station(store: Store, station_id: int) -> Record:
    return store.get("esports_stations", station_id)


def _check_station(_store: Store, values: Record) -> None:
    fee_cents(int(values["hourly_cents"]), MIN_BOOKING_MINUTES)
    if values["kind"] == "vr" and int(values["min_age"]) < 13:
        raise ValidationError("a VR station takes players aged 13 and over")


def _check_booking(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "station booking")
    minutes = int(minutes_between(starts, ends))
    if int(values["minutes"]) != minutes:
        raise ValidationError(f"minutes must be the computed {minutes}")
    station = _station(store, int(values["station_id"]))
    expected = fee_cents(int(station["hourly_cents"]), minutes)
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the computed {expected}")
    if int(values["youngest_age"]) < int(station["min_age"]):
        raise ValidationError(
            f"station {station['label']!r} takes players aged {station['min_age']} and over"
        )
    if not creating(values):
        return
    if station["status"] != "in_service":
        raise ConflictError(f"station {station['label']!r} is {station['status']}")
    for other in store.list("esports_bookings", where={"station_id": station["id"]}):
        if other["status"] not in ("booked", "checked_in"):
            continue
        clash = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if clash:
            raise ConflictError(f"station {station['label']!r} is already booked then")
    load = int(station["power_watts"]) + _concurrent_watts(store, starts, ends)
    if load > CIRCUIT_CAP_WATTS:
        raise ConflictError(
            f"concurrent stations would draw {load} W, over the {CIRCUIT_CAP_WATTS} W circuit"
        )
    if parse_ts(str(values["booked_at"])) >= starts:
        raise ValidationError("a booking cannot be made after it starts")


def _concurrent_watts(store: Store, starts: datetime, ends: datetime) -> int:
    stations = {int(row["id"]): int(row["power_watts"]) for row in store.list("esports_stations")}
    total = 0
    for booking in store.list("esports_bookings"):
        if booking["status"] not in ("booked", "checked_in"):
            continue
        clash = parse_ts(str(booking["starts_at"])) < ends and starts < parse_ts(
            str(booking["ends_at"])
        )
        if clash:
            total += stations.get(int(booking["station_id"]), 0)
    return total


def _check_entry(store: Store, values: Record) -> None:
    tournament = store.get("esports_tournaments", int(values["tournament_id"]))
    if int(values["paid_cents"]) != int(tournament["entry_cents"]):
        raise ValidationError(f"paid_cents must be the entry fee {tournament['entry_cents']}")
    if not creating(values):
        return
    if tournament["status"] != "open":
        raise ConflictError(f"tournament {tournament['name']!r} is {tournament['status']}")
    entries = [
        row
        for row in store.list("esports_entries", where={"tournament_id": tournament["id"]})
        if row["status"] == "entered"
    ]
    if len(entries) + 1 > int(tournament["max_players"]):
        raise ConflictError(
            f"tournament {tournament['name']!r} is full at {tournament['max_players']} players"
        )
    for row in entries:
        if str(row["player_email"]).lower() == str(values["player_email"]).lower():
            raise ConflictError(f"{values['player_email']} is already entered")
        if int(row["seed"]) == int(values["seed"]):
            raise ConflictError(f"seed {values['seed']} is already taken")
    if parse_ts(str(values["entered_at"])) >= parse_ts(str(tournament["starts_at"])):
        raise ValidationError("entries close when the tournament starts")


def _prize_pool(store: Store, tournament_id: int) -> int:
    entries = [
        row
        for row in store.list("esports_entries", where={"tournament_id": tournament_id})
        if row["status"] == "entered"
    ]
    return commands.total_cents(entries, "paid_cents")


def _check_result(store: Store, values: Record) -> None:
    tournament = store.get("esports_tournaments", int(values["tournament_id"]))
    pool = _prize_pool(store, int(tournament["id"]))
    expected = prize_cents(pool, int(values["place"]))
    if int(values["prize_cents"]) != expected:
        raise ValidationError(f"prize_cents must be the computed {expected} from pool {pool}")
    if creating(values):
        if tournament["status"] not in ("running", "completed"):
            raise ConflictError(f"tournament {tournament['name']!r} is {tournament['status']}")
        for row in store.list(
            "esports_results", where={"tournament_id": tournament["id"], "status": "recorded"}
        ):
            if int(row["place"]) == int(values["place"]):
                raise ConflictError(f"place {values['place']} is already recorded")
            if str(row["player_name"]).lower() == str(values["player_name"]).lower():
                raise ConflictError(f"{values['player_name']} already has a recorded place")


STATION_SPEC = spec(
    "esports_stations",
    label=text(max_length=40),
    kind=text(choices=STATION_KINDS),
    hourly_cents=money(),
    power_watts=count(minimum=1, maximum=3_000),
    min_age=count(maximum=21),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("label",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_station,
)

BOOKING_SPEC = spec(
    "esports_bookings",
    station_id=ref(),
    player_name=text(max_length=80),
    player_email=email("player_email"),
    starts_at=stamp(),
    ends_at=stamp(),
    minutes=count(minimum=1, maximum=960),
    youngest_age=count(maximum=120),
    fee_cents=money(),
    refunded_cents=money(default=0),
    booked_at=stamp(),
    status=status("booked", BOOKING_STATUSES),
    transitions={
        "booked": ("checked_in", "cancelled", "no_show"),
        "checked_in": ("completed",),
    },
    validate=_check_booking,
)

TOURNAMENT_SPEC = spec(
    "esports_tournaments",
    name=text(max_length=80),
    game=text(max_length=60),
    entry_cents=money(),
    starts_at=stamp(),
    max_players=count(minimum=2, maximum=256),
    status=status("open", ("open", "running", "completed", "cancelled")),
    unique=("name",),
    transitions={"open": ("running", "cancelled"), "running": ("completed",)},
)

ENTRY_SPEC = spec(
    "esports_entries",
    tournament_id=ref(),
    player_name=text(max_length=80),
    player_email=email("player_email"),
    seed=count(minimum=1, maximum=256),
    paid_cents=money(),
    entered_at=stamp(),
    status=status("entered", ("entered", "withdrawn")),
    transitions={"entered": ("withdrawn",)},
    validate=_check_entry,
)

RESULT_SPEC = recorded_spec(
    "esports_results",
    tournament_id=ref(),
    player_name=text(max_length=80),
    place=count(minimum=1, maximum=3),
    prize_cents=money(),
    recorded_at=stamp(),
    validate=_check_result,
)

SPECS = specs_of(STATION_SPEC, BOOKING_SPEC, TOURNAMENT_SPEC, ENTRY_SPEC, RESULT_SPEC)
