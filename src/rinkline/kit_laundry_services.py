"""Service layer for kit_laundry: specs, pure rules, and domain logic.

Split from ``kit_laundry`` (team kit laundry: weighed loads, hygiene wash, lost-item claims) so the
declarative and transactional half reads separately from the CLI
wiring; ``kit_laundry`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from rinkline import commands
from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

SOIL_LEVELS = ("light", "normal", "heavy")
DOSE_BASIS_POINTS = {"light": 80, "normal": 120, "heavy": 180}
CLAIM_KINDS = ("lost", "damaged", "stained")
MAX_LOAD_GRAMS = 25_000
MAX_ITEMS_PER_LOAD = 60
MIN_ITEM_GRAMS = 50
MINIMUM_FEE_CENTS = 1_500
LATE_CREDIT_BASIS_POINTS = 1_000
CLAIM_WINDOW_DAYS = 14
LOAD_STATUSES = ("received", "washing", "dried", "ready", "collected", "rejected")


def grams_from_kg(kilograms: Decimal) -> int:
    """Whole grams from a Decimal kilogram weight, fractions refused."""
    grams = kilograms * 1_000
    if grams != grams.to_integral_value():
        raise ValidationError(f"weight {kilograms} kg is not a whole number of grams")
    if grams <= 0:
        raise ValidationError("weight must be positive")
    return int(grams)


def detergent_grams(weight_grams: int, soil_level: str) -> int:
    """Detergent dose in grams: soil basis points of load weight."""
    try:
        dose_bp = DOSE_BASIS_POINTS[soil_level]
    except KeyError:
        raise ValidationError(f"unknown soil_level {soil_level!r}") from None
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    return max(1, (weight_grams * dose_bp + 9_999) // 10_000)


def load_fee_cents(price_per_kg_cents: int, weight_grams: int) -> int:
    """Fee from the per-kilogram rate, rounded up, with a floor."""
    if price_per_kg_cents < 1:
        raise ValidationError("price_per_kg_cents must be positive")
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    weighed = (price_per_kg_cents * weight_grams + 999) // 1_000
    return max(MINIMUM_FEE_CENTS, weighed)


def late_credit_cents(fee_cents: int, due_at: str, collected_at: str) -> int:
    """Basis-point credit when collection passes the promise."""
    if parse_ts(collected_at, "collected_at") <= parse_ts(due_at, "due_at"):
        return 0
    return fee_cents * LATE_CREDIT_BASIS_POINTS // 10_000


def _check_contract(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "laundry contract")
    if not creating(values):
        return
    for other in store.list("laundry_contracts", where={"status": "active"}):
        same_team = str(other["team_name"]).lower() == str(values["team_name"]).lower()
        overlaps = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if same_team and overlaps:
            raise ConflictError(
                f"{values['team_name']!r} already has an active laundry "
                f"contract #{other['id']} over that window"
            )


def _check_load(store: Store, values: Record) -> None:
    if not creating(values):
        return
    contract = store.get_in(
        "laundry_contracts", int(values["contract_id"]), ("active",), "laundry contract"
    )
    received = parse_ts(str(values["received_at"]), "received_at")
    if not parse_ts(str(contract["starts_at"])) <= received < parse_ts(str(contract["ends_at"])):
        raise ConflictError("load received outside the contract window")
    weight = int(values["weight_grams"])
    items = int(values["item_count"])
    if weight < items * MIN_ITEM_GRAMS:
        raise ValidationError(
            f"{items} items at {weight} grams is under {MIN_ITEM_GRAMS} grams an item; "
            "the scale or the count is wrong"
        )
    if int(values["wash_temp_c"]) < int(contract["hygiene_temp_c"]):
        raise ValidationError(
            f"wash_temp_c {values['wash_temp_c']} is under the hygiene "
            f"minimum {contract['hygiene_temp_c']} for this contract"
        )
    expected_dose = detergent_grams(weight, str(values["soil_level"]))
    if int(values["detergent_grams"]) != expected_dose:
        raise ValidationError(f"detergent_grams must be the computed {expected_dose}")
    expected_fee = load_fee_cents(int(contract["price_per_kg_cents"]), weight)
    if int(values["fee_cents"]) != expected_fee:
        raise ValidationError(f"fee_cents must be the computed {expected_fee}")
    promised = format_ts(received + timedelta(hours=int(contract["turnaround_hours"])))
    if str(values["due_at"]) != promised:
        raise ValidationError(f"due_at must be the promised {promised}")


def _check_cycle(store: Store, values: Record) -> None:
    if not creating(values):
        return
    load = store.get_in(
        "laundry_loads",
        int(values["load_id"]),
        ("received", "washing", "dried"),
        "laundry load",
    )
    starts = parse_ts(str(values["started_at"]), "started_at")
    ends = parse_ts(str(values["finished_at"]), "finished_at")
    require_order(starts, ends, "wash cycle")
    if starts < parse_ts(str(load["received_at"])):
        raise ValidationError("cycle starts before the load was received")
    for other in store.list(
        "laundry_cycles", where={"machine_label": values["machine_label"], "status": "recorded"}
    ):
        clash = parse_ts(str(other["started_at"])) < ends and starts < parse_ts(
            str(other["finished_at"])
        )
        if clash:
            raise ConflictError(
                f"machine {values['machine_label']!r} already runs cycle "
                f"#{other['id']} over that window"
            )


def _check_claim(store: Store, values: Record) -> None:
    if not creating(values):
        return
    load = store.get_in(
        "laundry_loads", int(values["load_id"]), ("ready", "collected"), "laundry load"
    )
    reported = parse_ts(str(values["reported_at"]), "reported_at")
    if reported < parse_ts(str(load["received_at"])):
        raise ValidationError("reported_at cannot precede the load being received")
    if load["collected_at"]:
        deadline = parse_ts(str(load["collected_at"])) + timedelta(days=CLAIM_WINDOW_DAYS)
        if reported > deadline:
            raise ConflictError(
                f"claims close {CLAIM_WINDOW_DAYS} days after collection; "
                f"this one was reported {format_ts(reported)}"
            )


CONTRACT_SPEC = spec(
    "laundry_contracts",
    team_name=text(max_length=80),
    contact_email=email(),
    price_per_kg_cents=money(maximum=100_000),
    turnaround_hours=count(minimum=2, maximum=168),
    hygiene_temp_c=count(minimum=40, maximum=90),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("active", ("active", "paused", "ended")),
    transitions={"active": ("paused", "ended"), "paused": ("active", "ended")},
    validate=_check_contract,
)

LOAD_SPEC = spec(
    "laundry_loads",
    contract_id=ref(),
    received_at=stamp(),
    weight_grams=count(minimum=1, maximum=MAX_LOAD_GRAMS),
    item_count=count(minimum=1, maximum=MAX_ITEMS_PER_LOAD),
    soil_level=text(choices=SOIL_LEVELS),
    wash_temp_c=count(minimum=20, maximum=95),
    detergent_grams=count(minimum=1, maximum=10_000),
    fee_cents=money(),
    due_at=stamp(),
    collected_at=stamp(required=False),
    credit_cents=money(default=0),
    status=status("received", LOAD_STATUSES),
    transitions={
        "received": ("washing", "rejected"),
        "washing": ("dried",),
        "dried": ("ready",),
        "ready": ("collected",),
    },
    validate=_check_load,
)

CYCLE_SPEC = recorded_spec(
    "laundry_cycles",
    load_id=ref(),
    machine_label=text(max_length=40),
    started_at=stamp(),
    finished_at=stamp(),
    water_litres=count(minimum=1, maximum=2_000),
    validate=_check_cycle,
)

CLAIM_SPEC = spec(
    "laundry_claims",
    load_id=ref(),
    item_label=text(max_length=80),
    kind=text(choices=CLAIM_KINDS),
    claimed_cents=money(),
    settled_cents=money(default=0),
    reported_at=stamp(),
    status=status("open", ("open", "settled", "rejected")),
    transitions={"open": ("settled", "rejected")},
    validate=_check_claim,
)

SPECS = specs_of(CONTRACT_SPEC, LOAD_SPEC, CYCLE_SPEC, CLAIM_SPEC)


def receive_load(
    store: Store,
    contract_id: int,
    received_at: str,
    weight_grams: int,
    item_count: int,
    soil_level: str,
    wash_temp_c: int,
) -> Record:
    """Receive a weighed load; dose, fee, and promise are computed."""
    received = parse_ts(received_at, "received_at")
    contract = store.get("laundry_contracts", contract_id)
    row = store.add(
        "laundry_loads",
        contract_id=contract_id,
        received_at=received_at,
        weight_grams=weight_grams,
        item_count=item_count,
        soil_level=soil_level,
        wash_temp_c=wash_temp_c,
        detergent_grams=detergent_grams(weight_grams, soil_level),
        fee_cents=load_fee_cents(int(contract["price_per_kg_cents"]), weight_grams),
        due_at=format_ts(received + timedelta(hours=int(contract["turnaround_hours"]))),
    )
    row["team_name"] = contract["team_name"]
    row["grams_per_item"] = weight_grams // item_count if item_count else 0
    return row


def run_cycle(
    store: Store,
    load_id: int,
    machine_label: str,
    started_at: str,
    finished_at: str,
    water_litres: int,
) -> Record:
    """Record a machine cycle and move the load into washing."""
    load = store.get("laundry_loads", load_id)
    with store.transaction():
        row = store.add(
            "laundry_cycles",
            load_id=load_id,
            machine_label=machine_label,
            started_at=started_at,
            finished_at=finished_at,
            water_litres=water_litres,
        )
        if load["status"] == "received":
            store.transition("laundry_loads", load_id, "washing")
    minutes = int(
        (parse_ts(finished_at, "finished_at") - parse_ts(started_at, "started_at")).total_seconds()
        // 60
    )
    row["cycle_minutes"] = minutes
    row["litres_per_kg_tenths"] = water_litres * 10_000 // int(load["weight_grams"])
    return row


def collect_load(store: Store, load_id: int, collected_at: str) -> Record:
    """Collect a ready load; lateness earns the recorded credit."""
    parse_ts(collected_at, "collected_at")
    load = store.get_in("laundry_loads", load_id, ("ready",), "laundry load")
    credit = late_credit_cents(int(load["fee_cents"]), str(load["due_at"]), collected_at)
    row = store.transition(
        "laundry_loads",
        load_id,
        "collected",
        {"collected_at": collected_at, "credit_cents": credit},
    )
    row["net_fee_cents"] = int(load["fee_cents"]) - credit
    row["late"] = credit > 0
    return row


def settle_claim(store: Store, claim_id: int, amount_cents: int) -> Record:
    """Settle part or all of a claim; full settlement closes it."""
    if amount_cents < 1:
        raise ValidationError("amount_cents must be at least 1")
    claim = store.get_in("laundry_claims", claim_id, ("open",), "laundry claim")
    settled = int(claim["settled_cents"]) + amount_cents
    if settled > int(claim["claimed_cents"]):
        raise ConflictError(
            f"settlements would reach {settled} cents, over the claimed {claim['claimed_cents']}"
        )
    if settled == int(claim["claimed_cents"]):
        row = store.transition("laundry_claims", claim_id, "settled", {"settled_cents": settled})
    else:
        row = store.patch("laundry_claims", claim_id, settled_cents=settled)
    row["outstanding_cents"] = int(claim["claimed_cents"]) - settled
    return row


def contract_position(store: Store, contract_id: int) -> Record:
    """Loads, weight, fees, credits, and open claims (manager)."""
    contract = store.get("laundry_contracts", contract_id)
    loads = store.list("laundry_loads", where={"contract_id": contract_id})
    load_ids = {int(row["id"]) for row in loads}
    claims = [row for row in store.list("laundry_claims") if int(row["load_id"]) in load_ids]
    fees = commands.total_cents(loads, "fee_cents")
    credits = commands.total_cents(loads, "credit_cents")
    return {
        "contract_id": contract_id,
        "team_name": contract["team_name"],
        "status": contract["status"],
        "loads": len(loads),
        "weight_grams": commands.total_cents(loads, "weight_grams"),
        "items": commands.total_cents(loads, "item_count"),
        "fees_cents": fees,
        "credits_cents": credits,
        "net_fees_cents": fees - credits,
        "open_claims": commands.count_where(claims, "status", "open"),
        "claims_outstanding_cents": sum(
            int(row["claimed_cents"]) - int(row["settled_cents"])
            for row in claims
            if row["status"] == "open"
        ),
    }


def laundry_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loads, water, detergent, and claim money over a window."""
    loads = store.between("laundry_loads", "received_at", start, end)
    cycles = store.between("laundry_cycles", "started_at", start, end, where={"status": "recorded"})
    claims = store.between("laundry_claims", "reported_at", start, end)
    return {
        "loads": len(loads),
        "loads_by_status": commands.counts_by(loads, "status", LOAD_STATUSES),
        "weight_grams": commands.total_cents(loads, "weight_grams"),
        "detergent_grams": commands.total_cents(loads, "detergent_grams"),
        "fees_cents": commands.total_cents(loads, "fee_cents"),
        "credits_cents": commands.total_cents(loads, "credit_cents"),
        "cycles": len(cycles),
        "water_litres": commands.total_cents(cycles, "water_litres"),
        "claims_open": commands.count_where(claims, "status", "open"),
        "contracts_active": store.count("laundry_contracts", {"status": "active"}),
    }


def quote_load(price_per_kg_cents: int, weight_grams: int, soil_level: str) -> Record:
    """Fee and detergent for a weighed load (viewer)."""
    return {
        "price_per_kg_cents": price_per_kg_cents,
        "weight_grams": weight_grams,
        "soil_level": soil_level,
        "detergent_grams": detergent_grams(weight_grams, soil_level),
        "fee_cents": load_fee_cents(price_per_kg_cents, weight_grams),
    }


def overdue_loads(store: Store, at: datetime) -> list[Record]:
    """Uncollected loads past their turnaround promise at a date.

    The credit is stated before collection so the desk can see
    what lateness already costs, in exact cents per load.
    """
    rows: list[Record] = []
    for load in store.list("laundry_loads", order="due_at"):
        if load["status"] in ("collected", "rejected"):
            continue
        due = parse_ts(str(load["due_at"]))
        if at <= due:
            continue
        contract = store.get("laundry_contracts", int(load["contract_id"]))
        rows.append(
            {
                "load_id": load["id"],
                "team_name": contract["team_name"],
                "status": load["status"],
                "due_at": load["due_at"],
                "hours_overdue": int((at - due).total_seconds() // 3_600),
                "credit_due_cents": late_credit_cents(
                    int(load["fee_cents"]), str(load["due_at"]), format_ts(at)
                ),
            }
        )
    return rows


def team_load_history(
    store: Store, contract_id: int, start: datetime, end: datetime
) -> list[Record]:
    """One contract's loads in a window with net fees stated.

    The team manager asking what the kit cost this month gets
    load by load answers, credits already taken off, rather
    than a single total nobody can tie to a match.
    """
    contract = store.get("laundry_contracts", contract_id)
    loads = store.between(
        "laundry_loads", "received_at", start, end, where={"contract_id": contract_id}
    )
    return [
        {
            "load_id": load["id"],
            "team_name": contract["team_name"],
            "received_at": load["received_at"],
            "weight_grams": load["weight_grams"],
            "item_count": load["item_count"],
            "status": load["status"],
            "fee_cents": load["fee_cents"],
            "credit_cents": load["credit_cents"],
            "net_fee_cents": int(load["fee_cents"]) - int(load["credit_cents"]),
        }
        for load in loads
    ]
