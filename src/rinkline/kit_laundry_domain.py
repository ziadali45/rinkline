"""Domain layer for kit_laundry: constants, pure rules, validators, specs.

Split from ``kit_laundry_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``kit_laundry_services`` re-exports
these names for existing callers, and ``kit_laundry`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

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
