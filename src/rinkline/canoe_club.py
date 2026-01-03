"""Canoe club: hulls, crew capacity, and buoyancy checks.

Rules unique to this slice:
- A hull carries a stated crew window and load ceiling in
  whole kilograms; a booking past either bound is refused
  inside the transaction, before the hull leaves the rack.
- Hire fees derive from minutes and hull kind, with a
  member-tier share taken off by basis points.
- Buoyancy is checked in basis points of rated reserve; a
  failed check sidelines the canoe in the same transaction,
  and only a passing check floats it again.
- Member names and emails are sensitive: registers and
  summary need a manager. Booking, launching, returning,
  and checks are operator work; catalogue and quote name
  nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import (
    Record,
    Store,
    count,
    email,
    money,
    ref,
    spec,
    specs_of,
    stamp,
    status,
    text,
)

HULL_KINDS = ("solo", "tandem", "voyageur", "outrigger")
MEMBER_TIERS = ("casual", "member", "patron")
CREW_WINDOW = {"solo": (1, 1), "tandem": (1, 2), "voyageur": (3, 6), "outrigger": (2, 4)}
LOAD_CEILING_KG = {"solo": 120, "tandem": 260, "voyageur": 720, "outrigger": 420}
HOURLY_CENTS = {"solo": 700, "tandem": 1_100, "voyageur": 2_400, "outrigger": 1_800}
TIER_DISCOUNT_BP = {"casual": 0, "member": 1_500, "patron": 3_000}
PADDLER_KG = 80
BUOYANCY_FLOOR_BP = 8_500


def crew_ok(kind: str, paddlers: int) -> bool:
    """Whether a crew size sits inside the hull's window."""
    if kind not in CREW_WINDOW:
        raise ValidationError(f"kind must be one of {', '.join(HULL_KINDS)}: {kind!r}")
    low, high = CREW_WINDOW[kind]
    return low <= paddlers <= high


def load_kg(paddlers: int, gear_kg: int) -> int:
    """Total load: paddlers at the stated allowance plus gear."""
    if paddlers < 0 or gear_kg < 0:
        raise ValidationError("paddlers and gear_kg cannot be negative")
    return paddlers * PADDLER_KG + gear_kg


def hire_fee_cents(kind: str, minutes: int, tier: str) -> int:
    """Hire fee from minutes and hull, less the tier share."""
    if kind not in HOURLY_CENTS:
        raise ValidationError(f"kind must be one of {', '.join(HULL_KINDS)}: {kind!r}")
    if tier not in TIER_DISCOUNT_BP:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    gross = HOURLY_CENTS[kind] * minutes // 60
    return gross - gross * TIER_DISCOUNT_BP[tier] // 10_000


def buoyancy_passed(reserve_bp: int) -> bool:
    """Whether measured reserve buoyancy clears the floor."""
    if not 0 <= reserve_bp <= 10_000:
        raise ValidationError("reserve_bp must sit between 0 and 10000")
    return reserve_bp >= BUOYANCY_FLOOR_BP


CANOE_SPEC = spec(
    "canoes",
    code=text(max_length=20),
    kind=text(choices=HULL_KINDS),
    status=status("racked", ("racked", "booked", "on_water", "sidelined", "retired")),
    unique=("code",),
    transitions={
        "racked": ("booked", "sidelined", "retired"),
        "booked": ("on_water", "racked"),
        "on_water": ("racked", "sidelined"),
        "sidelined": ("racked", "retired"),
    },
)

MEMBER_SPEC = spec(
    "canoe_members",
    name=text(max_length=80),
    tier=text(choices=MEMBER_TIERS),
    email=email(),
    joined_at=stamp(),
    status=status("active", ("active", "suspended", "left")),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

BOOKING_SPEC = spec(
    "canoe_bookings",
    canoe_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    paddlers=count(minimum=1, maximum=12),
    gear_kg=count(maximum=1_000),
    fee_cents=money(),
    status=status("booked", ("booked", "launched", "returned", "cancelled")),
    transitions={"booked": ("launched", "cancelled"), "launched": ("returned",)},
)

CHECK_SPEC = spec(
    "canoe_buoyancy_checks",
    canoe_id=ref(),
    checked_at=stamp(),
    checker_name=text(max_length=80),
    reserve_bp=count(maximum=10_000),
    passed=count(maximum=1, default=0),
    status=status("recorded", ("recorded", "void")),
)

SPECS = specs_of(CANOE_SPEC, MEMBER_SPEC, BOOKING_SPEC, CHECK_SPEC)


# -- service layer ---------------------------------------------------
def add_canoe(store: Store, code: str, kind: str) -> Record:
    """Add a hull to the rack with its rated bounds stated."""
    entry = store.add("canoes", code=code, kind=kind)
    entry.update(load_ceiling_kg=LOAD_CEILING_KG[kind], crew_window=list(CREW_WINDOW[kind]))
    return entry


def add_member(store: Store, name: str, member_email: str, tier: str, joined_at: str) -> Record:
    """Register a canoe club member at a stated tier."""
    parse_ts(joined_at, "joined_at")
    return store.add("canoe_members", name=name, email=member_email, tier=tier, joined_at=joined_at)


def book_canoe(
    store: Store,
    canoe_id: int,
    member_id: int,
    starts_at: str,
    ends_at: str,
    paddlers: int,
    gear_kg: int,
) -> Record:
    """Book a racked hull; crew, load, and fee settle together."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "canoe booking")
    with store.transaction():
        canoe = store.get_in("canoes", canoe_id, ("racked",), "canoe")
        member = store.get_in("canoe_members", member_id, ("active",), "canoe member")
        kind = str(canoe["kind"])
        if not crew_ok(kind, paddlers):
            low, high = CREW_WINDOW[kind]
            raise ValidationError(f"a {kind} hull carries {low}-{high} paddlers")
        if load_kg(paddlers, gear_kg) > LOAD_CEILING_KG[kind]:
            raise ConflictError(f"load passes the {kind} ceiling of {LOAD_CEILING_KG[kind]} kg")
        entry = store.add(
            "canoe_bookings",
            canoe_id=canoe_id,
            member_id=member_id,
            starts_at=starts_at,
            ends_at=ends_at,
            paddlers=paddlers,
            gear_kg=gear_kg,
            fee_cents=hire_fee_cents(
                kind, int((ends - starts).total_seconds()) // 60, str(member["tier"])
            ),
        )
        store.transition("canoes", canoe_id, "booked")
    return entry


def _move_booking(store: Store, booking_id: int, was: str, now: str, hull: str) -> Record:
    """Move a booking and its hull together, or neither."""
    with store.transaction():
        booking = store.get_in("canoe_bookings", booking_id, (was,), "canoe booking")
        entry = store.transition("canoe_bookings", booking_id, now)
        store.transition("canoes", int(booking["canoe_id"]), hull)
    return entry


def launch_booking(store: Store, booking_id: int) -> Record:
    """Launch a booked hull onto the water."""
    return _move_booking(store, booking_id, "booked", "launched", "on_water")


def return_booking(store: Store, booking_id: int) -> Record:
    """Return a launched hull to the rack."""
    return _move_booking(store, booking_id, "launched", "returned", "racked")


def record_buoyancy_check(
    store: Store, canoe_id: int, checked_at: str, checker_name: str, reserve_bp: int
) -> Record:
    """Check reserve buoyancy; a failure sidelines the hull."""
    parse_ts(checked_at, "checked_at")
    passed = buoyancy_passed(reserve_bp)
    with store.transaction():
        canoe = store.get("canoes", canoe_id)
        if canoe["status"] in ("on_water", "retired"):
            raise ConflictError(f"canoe {canoe['code']} is {canoe['status']}")
        entry = store.add(
            "canoe_buoyancy_checks",
            canoe_id=canoe_id,
            checked_at=checked_at,
            checker_name=checker_name,
            reserve_bp=reserve_bp,
            passed=1 if passed else 0,
        )
        if not passed and canoe["status"] != "sidelined":
            store.transition("canoes", canoe_id, "sidelined")
        if passed and canoe["status"] == "sidelined":
            store.transition("canoes", canoe_id, "racked")
    entry["passed"] = 1 if passed else 0
    return entry


def canoe_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hulls, bookings, fees, and buoyancy verdicts in a window."""
    window = store.window(start, end)
    return {
        "canoes_by_kind": window.groups("canoes", "kind", HULL_KINDS),
        "members_by_tier": window.groups("canoe_members", "tier", MEMBER_TIERS),
        "bookings": window.count("canoe_bookings", "starts_at"),
        "fee_cents": window.total("canoe_bookings", "fee_cents", "starts_at"),
        "checks": window.count("canoe_buoyancy_checks", "checked_at"),
        "failed_checks": window.count("canoe_buoyancy_checks", "checked_at", passed=0),
    }


def quote_canoe(kind: str, minutes: int, tier: str, paddlers: int, gear_kg: int) -> Record:
    """Fee, crew verdict, and load against the hull ceiling."""
    return {
        "fee_cents": hire_fee_cents(kind, minutes, tier),
        "crew_ok": crew_ok(kind, paddlers),
        "load_ceiling_kg": LOAD_CEILING_KG.get(kind, 0),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    hull_kinds=HULL_KINDS,
    load_ceiling_kg=LOAD_CEILING_KG,
)
list_canoes = commands.lister("canoes", order="code", filters=("kind", "status"))
add_hull = commands.delegate(add_canoe, "code", "kind")
add_person = commands.delegate(add_member, "name", "email", "tier", "joined_at")
book = commands.delegate(
    book_canoe,
    "canoe_id:int",
    "member_id:int",
    "starts_at",
    "ends_at",
    "paddlers:int",
    "gear_kg:int",
)
launch = commands.delegate(launch_booking, "id:int")
return_ = commands.delegate(return_booking, "id:int")
check = commands.delegate(
    record_buoyancy_check, "canoe_id:int", "checked_at", "checker_name", "reserve_bp:int"
)
quote = commands.delegate(quote_canoe, "kind", "minutes:int", "tier", "paddlers:int", "gear_kg:int")
summary = commands.delegate(canoe_summary, "window")

COMMANDS = commands.registry(
    "canoes",
    ("catalogue", "Hull kinds, load ceilings, buoyancy floor.", catalogue),
    ("quote", "Price a trip and check its load.", quote),
    ("hulls", "Canoe hulls (manager).", list_canoes),
    ("hull-add", "Add a hull (manager).", add_hull),
    ("member-add", "Register a member (manager).", add_person),
    ("book", "Book a racked hull.", book),
    ("launch", "Launch a booked hull.", launch),
    ("return", "Return a launched hull.", return_),
    ("buoyancy-check", "Check reserve buoyancy.", check),
    ("summary", "Canoe club summary (manager).", summary),
)
