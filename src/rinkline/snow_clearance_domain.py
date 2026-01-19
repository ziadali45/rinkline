"""Snow clearance domain: zones, rates, and contract specs.

Trigger depths, visit rates, late credits, zone parsing,
validators, and specs, split from logging and paying visits.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

ZONES = ("car_park", "access_road", "fire_lane", "footpaths")
MANDATORY_ZONE = "fire_lane"
MIN_TRIGGER_MM = 10
MAX_TRIGGER_MM = 200
MAX_DEPTH_MM = 1_000
PRECAUTIONARY_BASIS_POINTS = 5_000
LATE_CREDIT_BASIS_POINTS = 1_000
MAX_RESPONSE_MINUTES = 480
CONTRACT_STATUSES = ("active", "closed", "cancelled")
VISIT_KINDS = ("triggered", "precautionary")


def visit_rate_cents(rate_cents: int, depth_mm: int, trigger_mm: int) -> int:
    """Full rate at or past the trigger; half, floored, below it."""
    if rate_cents <= 0:
        raise ValidationError("rate_cents must be positive")
    if depth_mm < 0 or trigger_mm <= 0:
        raise ValidationError("depth cannot be negative and trigger must be positive")
    if depth_mm >= trigger_mm:
        return rate_cents
    return rate_cents * PRECAUTIONARY_BASIS_POINTS // 10_000


def late_credit_cents(rate_cents: int, response_minutes: int, contracted_minutes: int) -> int:
    """Ten percent of the visit rate back when arrival runs late."""
    if rate_cents <= 0 or contracted_minutes <= 0:
        raise ValidationError("rate and contracted minutes must be positive")
    if response_minutes < 0:
        raise ValidationError("response_minutes cannot be negative")
    if response_minutes <= contracted_minutes:
        return 0
    return rate_cents * LATE_CREDIT_BASIS_POINTS // 10_000


def response_minutes(called_at: str, arrived_at: str) -> int:
    """Whole minutes from call to arrival, never negative."""
    called = parse_ts(called_at, "called_at")
    arrived = parse_ts(arrived_at, "arrived_at")
    if arrived < called:
        raise ValidationError("arrival cannot sit before the call")
    return int((arrived - called).total_seconds()) // 60


def parse_zones(zones: str) -> tuple[str, ...]:
    """A comma list of zone names, each checked against the catalogue."""
    named = tuple(part.strip() for part in zones.split(",") if part.strip())
    if not named:
        raise ValidationError("at least one zone must be named")
    unknown = [zone for zone in named if zone not in ZONES]
    if unknown:
        raise ValidationError(f"unknown zones {unknown}; choose from {ZONES}")
    if len(named) != len(set(named)):
        raise ValidationError("zones cannot repeat")
    return named


def _check_contract(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["season_starts_at"]), "season_starts_at")
    ends = parse_ts(str(values["season_ends_at"]), "season_ends_at")
    if ends <= starts:
        raise ValidationError("season_ends_at must sit after season_starts_at")
    if (ends - starts).days < 30:
        raise ValidationError("a clearance season runs at least thirty days")
    parse_zones(str(values["zones"]))


def _check_visit(store: Store, values: Record) -> None:
    contract = store.get("snow_contracts", int(values["contract_id"]))
    if contract["status"] != "active":
        raise ConflictError(f"contract #{contract['id']} is {contract['status']}")
    cleared = parse_zones(str(values["zones_cleared"]))
    contracted = parse_zones(str(contract["zones"]))
    outside = [zone for zone in cleared if zone not in contracted]
    if outside:
        raise ValidationError(f"zones {outside} are not in this contract")
    called = parse_ts(str(values["called_at"]), "called_at")
    arrived = parse_ts(str(values["arrived_at"]), "arrived_at")
    finished = parse_ts(str(values["finished_at"]), "finished_at")
    if arrived < called or finished < arrived:
        raise ValidationError("visit stamps must run call, arrival, finish in order")
    season_start = parse_ts(str(contract["season_starts_at"]), "season_starts_at")
    season_end = parse_ts(str(contract["season_ends_at"]), "season_ends_at")
    if not season_start <= called <= season_end:
        raise ValidationError("the call sits outside the contract season")


CONTRACT_SPEC = spec(
    "snow_contracts",
    contractor_name=text(max_length=100),
    contractor_email=email(),
    zones=text(max_length=120),
    season_starts_at=stamp(),
    season_ends_at=stamp(),
    trigger_mm=count(minimum=MIN_TRIGGER_MM, maximum=MAX_TRIGGER_MM),
    visit_rate_cents=count(minimum=1, maximum=1_000_000),
    response_minutes=count(minimum=1, maximum=MAX_RESPONSE_MINUTES),
    salt_allowance_kg=count(maximum=1_000_000, default=0),
    status=status("active", CONTRACT_STATUSES),
    transitions={"active": ("closed", "cancelled")},
    validate=_check_contract,
)
VISIT_SPEC = spec(
    "snow_visits",
    contract_id=ref(),
    called_at=stamp(),
    arrived_at=stamp(),
    finished_at=stamp(),
    depth_mm=count(maximum=MAX_DEPTH_MM),
    zones_cleared=text(max_length=120),
    salt_kg=count(maximum=100_000, default=0),
    kind=text(choices=VISIT_KINDS),
    status=status("complete", ("complete", "incomplete")),
    transitions={"incomplete": ("complete",)},
    validate=_check_visit,
)
TOPUP_SPEC = recorded_spec(
    "snow_salt_topups",
    contract_id=ref(),
    extra_kg=count(minimum=1, maximum=1_000_000),
    approved_at=stamp(),
    operator_name=text(max_length=80),
)
PAYMENT_SPEC = recorded_spec(
    "snow_payments",
    contract_id=ref(),
    amount_cents=count(minimum=1, maximum=100_000_000),
    paid_at=stamp(),
    operator_name=text(max_length=80),
)
SPECS = specs_of(CONTRACT_SPEC, VISIT_SPEC, TOPUP_SPEC, PAYMENT_SPEC)
