"""Snow clearance contracts: keeping the car park passable.

Rules unique to this slice:
- A contract covers named zones (car park, access road, fire
  lane, footpaths) for a season window at a per-visit rate in
  exact cents, with a trigger depth in whole millimetres: the
  contractor attends when measured snow reaches the trigger,
  not when somebody feels nervous looking out of the window.
- Each visit is logged with the measured depth before clearing,
  the zones actually cleared, and start and finish stamps. A
  visit under the trigger depth is recorded as a precautionary
  attendance and paid at half rate, floored, so calling the
  contractor out early is a priced decision, not a free one.
- The fire lane is never optional: a visit that leaves the fire
  lane uncleared is flagged incomplete and paid nothing until a
  follow-up visit clears it, because a blocked fire lane is the
  one failure this contract exists to prevent.
- Salt and grit spread are logged in whole kilograms per visit
  against a season allowance in the contract; spreading past
  the allowance needs a manager-approved top-up row first, so
  the salt bill cannot quietly double in a hard February.
- Response time is measured from the call stamp to arrival:
  inside the contracted minutes is on time, past it earns a
  service credit of ten percent of the visit rate, floored,
  deducted in the position rather than argued on the invoice.
- Season invoicing totals visits by kind, credits, and salt
  against allowance. The contract closes only after its season
  window, with no incomplete visit outstanding.
- Contractor contacts and money are sensitive: contracts,
  visits with costs, top-ups, and the summary need a manager;
  the zone catalogue stays viewer-safe.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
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


def log_visit(
    store: Store,
    contract_id: int,
    called_at: str,
    arrived_at: str,
    finished_at: str,
    depth_mm: int,
    zones_cleared: str,
    salt_kg: int,
) -> Record:
    """Log a visit; kind and completeness follow depth and zones."""
    contract = store.get_in("snow_contracts", contract_id, ("active",), "contract")
    cleared = parse_zones(zones_cleared)
    allowance = salt_allowance_kg(store, contract_id)
    used = salt_used_kg(store, contract_id)
    if used + salt_kg > allowance:
        raise ValidationError(
            f"salt allowance is {allowance} kg, {used} already spread; "
            "a manager top-up must land first"
        )
    kind = "triggered" if depth_mm >= int(contract["trigger_mm"]) else "precautionary"
    complete = MANDATORY_ZONE not in parse_zones(str(contract["zones"])) or (
        MANDATORY_ZONE in cleared
    )
    row = store.add(
        "snow_visits",
        contract_id=contract_id,
        called_at=called_at,
        arrived_at=arrived_at,
        finished_at=finished_at,
        depth_mm=depth_mm,
        zones_cleared=",".join(cleared),
        salt_kg=salt_kg,
        kind=kind,
        status="complete" if complete else "incomplete",
    )
    row["payable_cents"] = visit_payable_cents(store, int(row["id"]))
    return row


def visit_payable_cents(store: Store, visit_id: int) -> int:
    """What one visit earns: rate by kind, less any late credit."""
    visit = store.get("snow_visits", visit_id)
    if visit["status"] == "incomplete":
        return 0
    contract = store.get("snow_contracts", int(visit["contract_id"]))
    rate = visit_rate_cents(
        int(contract["visit_rate_cents"]), int(visit["depth_mm"]), int(contract["trigger_mm"])
    )
    credit = late_credit_cents(
        rate,
        response_minutes(str(visit["called_at"]), str(visit["arrived_at"])),
        int(contract["response_minutes"]),
    )
    return rate - credit


def complete_visit(store: Store, visit_id: int, zones_cleared: str) -> Record:
    """Finish an incomplete visit once the fire lane is cleared."""
    visit = store.get_in("snow_visits", visit_id, ("incomplete",), "visit")
    cleared = set(parse_zones(str(visit["zones_cleared"]))) | set(parse_zones(zones_cleared))
    if MANDATORY_ZONE not in cleared:
        raise ValidationError(f"the {MANDATORY_ZONE} must be cleared to complete the visit")
    return store.transition(
        "snow_visits", visit_id, "complete", {"zones_cleared": ",".join(sorted(cleared))}
    )


def salt_allowance_kg(store: Store, contract_id: int) -> int:
    """Contract allowance plus every approved top-up, in kilograms."""
    contract = store.get("snow_contracts", contract_id)
    topups = store.sum_field(
        "snow_salt_topups", "extra_kg", {"contract_id": contract_id, "status": "recorded"}
    )
    return int(contract["salt_allowance_kg"]) + topups


def salt_used_kg(store: Store, contract_id: int) -> int:
    """Salt spread across every logged visit on the contract."""
    return store.sum_field("snow_visits", "salt_kg", {"contract_id": contract_id})


def approve_salt_topup(
    store: Store, contract_id: int, extra_kg: int, approved_at: str, operator: str
) -> Record:
    """Approve extra salt past the allowance, by name, before spreading."""
    store.get_in("snow_contracts", contract_id, ("active",), "contract")
    return store.add(
        "snow_salt_topups",
        contract_id=contract_id,
        extra_kg=extra_kg,
        approved_at=approved_at,
        operator_name=operator,
    )


def contract_position(store: Store, contract_id: int) -> Record:
    """Visits, payable total, salt, and payments for one contract."""
    contract = store.get("snow_contracts", contract_id)
    visits = store.list("snow_visits", where={"contract_id": contract_id})
    payable = sum(visit_payable_cents(store, int(row["id"])) for row in visits)
    paid = store.sum_field(
        "snow_payments", "amount_cents", {"contract_id": contract_id, "status": "recorded"}
    )
    return {
        "contract_id": contract_id,
        "status": contract["status"],
        "visits": len(visits),
        "triggered_visits": sum(1 for row in visits if row["kind"] == "triggered"),
        "precautionary_visits": sum(1 for row in visits if row["kind"] == "precautionary"),
        "incomplete_visits": sum(1 for row in visits if row["status"] == "incomplete"),
        "payable_cents": payable,
        "paid_cents": paid,
        "outstanding_cents": payable - paid,
        "salt_used_kg": salt_used_kg(store, contract_id),
        "salt_allowance_kg": salt_allowance_kg(store, contract_id),
    }


def pay_contract(
    store: Store, contract_id: int, amount_cents: int, paid_at: str, operator: str
) -> Record:
    """Pay the contractor, never past what visits have earned."""
    position = contract_position(store, contract_id)
    if amount_cents > int(position["outstanding_cents"]):
        raise ValidationError(
            f"payment passes the {position['outstanding_cents']} cents outstanding"
        )
    return store.add(
        "snow_payments",
        contract_id=contract_id,
        amount_cents=amount_cents,
        paid_at=paid_at,
        operator_name=operator,
    )


def close_contract(store: Store, contract_id: int, at: str) -> Record:
    """Close after the season with no incomplete visit outstanding."""
    contract = store.get_in("snow_contracts", contract_id, ("active",), "contract")
    if parse_ts(at, "at") < parse_ts(str(contract["season_ends_at"]), "season_ends_at"):
        raise ConflictError(f"the season runs until {contract['season_ends_at']}")
    position = contract_position(store, contract_id)
    if int(position["incomplete_visits"]):
        raise ConflictError("incomplete visits remain; the fire lane comes first")
    return store.transition("snow_contracts", contract_id, "closed")


def snow_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Contracts, visits by kind, salt, and money over a window."""
    w = store.window(start, end)
    visits = w.rows("snow_visits", "called_at")
    return {
        "contracts": w.count("snow_contracts", "season_starts_at"),
        "visits": len(visits),
        "triggered_visits": sum(1 for row in visits if row["kind"] == "triggered"),
        "precautionary_visits": sum(1 for row in visits if row["kind"] == "precautionary"),
        "incomplete_visits": sum(1 for row in visits if row["status"] == "incomplete"),
        "deepest_mm": max((int(row["depth_mm"]) for row in visits), default=0),
        "salt_kg": w.total("snow_visits", "salt_kg", "called_at"),
        "payable_cents": sum(visit_payable_cents(store, int(row["id"])) for row in visits),
        "paid_cents": w.total("snow_payments", "amount_cents", "paid_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    zones=ZONES,
    mandatory_zone=MANDATORY_ZONE,
    trigger_mm_range=(MIN_TRIGGER_MM, MAX_TRIGGER_MM),
    precautionary_basis_points=PRECAUTIONARY_BASIS_POINTS,
    late_credit_basis_points=LATE_CREDIT_BASIS_POINTS,
)
list_contracts = commands.lister("snow_contracts", order="season_starts_at", filters=("status",))
create = commands.creator(
    "snow_contracts",
    (
        "contractor_name",
        "contractor_email",
        "zones",
        "season_starts_at",
        "season_ends_at",
        "trigger_mm",
        "visit_rate_cents",
        "response_minutes",
        "salt_allowance_kg",
    ),
)
visit = commands.delegate(
    log_visit,
    "contract_id:int",
    "called_at",
    "arrived_at",
    "finished_at",
    "depth_mm:int",
    "zones_cleared",
    "salt_kg:int",
)
list_visits = commands.lister(
    "snow_visits", order="called_at", filters=("kind", "status"), int_filters=("contract_id",)
)
complete = commands.delegate(complete_visit, "id:int", "zones_cleared")
topup = commands.delegate(
    approve_salt_topup, "contract_id:int", "extra_kg:int", "approved_at", "@actor"
)
position = commands.delegate(contract_position, "id:int")
pay = commands.delegate(pay_contract, "id:int", "amount_cents:int", "paid_at", "@actor")
close = commands.delegate(close_contract, "id:int", "at")
cancel = commands.transitioner("snow_contracts", "cancelled")
summary = commands.delegate(snow_summary, "window")

COMMANDS = commands.registry(
    "snow",
    ("catalogue", "Snow clearance zones and trigger rules.", catalogue),
    ("contracts", "Clearance contracts (manager).", list_contracts),
    ("create", "Sign a clearance contract (manager).", create),
    ("visit", "Log a clearance visit (manager).", visit),
    ("visits", "Clearance visits (manager).", list_visits),
    ("complete-visit", "Complete a visit; fire lane cleared (manager).", complete),
    ("salt-topup", "Approve extra salt allowance (manager).", topup),
    ("position", "One contract's position (manager).", position),
    ("pay", "Pay the contractor (manager).", pay),
    ("close", "Close a finished season (manager).", close),
    ("cancel", "Cancel a contract (manager).", cancel),
    ("summary", "Snow clearance summary (manager).", summary),
)
