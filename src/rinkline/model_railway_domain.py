"""Domain layer for the model railway club: layouts and exhibitions.

Split from ``model_railway_services`` so the declarative half
reads separately from the transactional service functions;
``model_railway`` wires the CLI. Speeds are whole millimetres
per second on the model and tenths of a kilometre per hour at
full size, gradients basis points, money integer cents, and
locomotive weights whole grams.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

SCALES = ("o", "oo", "ho", "tt", "n", "z")
# Prototype millimetres per model millimetre, by scale. The club
# runs British OO beside continental HO, so both ratios are stated
# rather than treating one as a spelling of the other.
SCALE_RATIOS = {"o": 43, "oo": 76, "ho": 87, "tt": 120, "n": 148, "z": 220}
GAUGES_MM = {"o": 32, "oo": 16, "ho": 16, "tt": 12, "n": 9, "z": 6}
POWER_KINDS = ("dc", "dcc", "battery", "clockwork")
FAULT_KINDS = ("motor", "pickup", "coupling", "decoder", "gear", "body")
SEVERITIES = ("minor", "major", "grounded")
# Exhibition frontage rate per metre of layout, cents, by scale:
# an O gauge layout eats hall space an N gauge board does not.
FRONTAGE_RATE_CENTS = {"o": 900, "oo": 650, "ho": 650, "tt": 500, "n": 400, "z": 300}
LAYOUT_STATUSES = ("available", "in_store", "under_repair", "retired")
LOCO_STATUSES = ("available", "on_layout", "under_repair", "retired")
EXHIBITION_STATUSES = ("scheduled", "open", "closed", "cancelled")
ENTRY_STATUSES = ("entered", "confirmed", "withdrawn", "shown")
FAULT_STATUSES = ("reported", "in_workshop", "resolved", "written_off")
MAX_GRADIENT_BP = 400
DERAILMENT_FLAG_BP = 2_000


def scale_ratio(scale: str) -> int:
    """Prototype-to-model ratio for a scale, refused if unknown."""
    if scale not in SCALE_RATIOS:
        raise ValidationError(f"scale must be one of {', '.join(SCALES)}: {scale!r}")
    return SCALE_RATIOS[scale]


def scale_speed_tenths_kmh(model_mm_per_second: int, scale: str) -> int:
    """Full-size speed a model pace represents, tenths of km/h.

    A model covering 300 mm in a second at OO is doing the work
    of a prototype at 300 * 76 mm per second, which is 82.1 km/h
    once the millimetres and seconds are carried through exactly.
    """
    if model_mm_per_second < 0:
        raise ValidationError("model_mm_per_second must not be negative")
    return model_mm_per_second * scale_ratio(scale) * 36 // 1_000


def gradient_bp(rise_mm: int, run_mm: int) -> int:
    """Gradient as basis points of rise over run, sign kept."""
    if run_mm < 1:
        raise ValidationError("run_mm must be positive")
    return rise_mm * 10_000 // run_mm


def gradient_climbable(rise_mm: int, run_mm: int) -> bool:
    """Whether a gradient sits inside what club locos will climb."""
    return abs(gradient_bp(rise_mm, run_mm)) <= MAX_GRADIENT_BP


def exhibition_fee_cents(base_fee_cents: int, scale: str, frontage_m: int) -> int:
    """Entry fee: the hall base plus frontage at the scale rate."""
    if base_fee_cents < 0:
        raise ValidationError("base_fee_cents must not be negative")
    if frontage_m < 1:
        raise ValidationError("frontage_m must be positive")
    scale_ratio(scale)
    return base_fee_cents + FRONTAGE_RATE_CENTS[scale] * frontage_m


def power_draw_tenths_watt(trains: int, milliamps_each: int, volts_tenths: int) -> int:
    """Layout power draw in tenths of a watt from train currents."""
    if trains < 0 or milliamps_each < 0 or volts_tenths < 0:
        raise ValidationError("trains, milliamps_each, and volts_tenths must not be negative")
    return trains * milliamps_each * volts_tenths // 1_000


def derailment_bp(derailments: int, trains_run: int) -> int:
    """Derailments per train run, exact basis points."""
    return basis_points(derailments, trains_run, "trains run")


def fault_priority_bp(severity: str, age_days: int) -> int:
    """Workshop priority: severity weight plus waiting time."""
    weights = {"minor": 1_000, "major": 4_000, "grounded": 8_000}
    if severity not in weights:
        raise ValidationError(f"severity must be one of {', '.join(SEVERITIES)}: {severity!r}")
    if age_days < 0:
        raise ValidationError("age_days must not be negative")
    return min(10_000, weights[severity] + age_days * 100)


def decoder_address_ok(address: int, power_kind: str) -> bool:
    """DCC addresses run 1-9999; other power carries address zero."""
    if power_kind not in POWER_KINDS:
        raise ValidationError(f"power_kind must be one of {', '.join(POWER_KINDS)}")
    if power_kind == "dcc":
        return 1 <= address <= 9_999
    return address == 0


def _check_layout(_store: Store, values: Record) -> None:
    scale = str(values["scale"])
    gauge = int(values["gauge_mm"])
    if gauge != GAUGES_MM[scale]:
        raise ValidationError(f"{scale} gauge is {GAUGES_MM[scale]} mm, not {gauge} mm")


def _check_loco(store: Store, values: Record) -> None:
    layout = store.get("rail_layouts", int(values["layout_id"]))
    if str(values["scale"]) != str(layout["scale"]):
        raise ConflictError(
            f"locomotive scale {values['scale']} does not match layout {layout['code']}"
        )
    if not decoder_address_ok(int(values["decoder_address"]), str(values["power_kind"])):
        raise ValidationError("decoder_address does not fit the power kind")
    if creating(values):
        clash = store.count(
            "rail_locomotives",
            {
                "layout_id": values["layout_id"],
                "decoder_address": values["decoder_address"],
                "status": ("available", "on_layout"),
            },
        )
        if int(values["decoder_address"]) > 0 and clash:
            raise ConflictError("decoder address already runs on this layout")


def _check_exhibition(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "exhibition")


def _check_entry(store: Store, values: Record) -> None:
    exhibition = store.get("rail_exhibitions", int(values["exhibition_id"]))
    layout = store.get("rail_layouts", int(values["layout_id"]))
    expected = exhibition_fee_cents(
        int(exhibition["base_fee_cents"]), str(layout["scale"]), int(layout["frontage_m"])
    )
    require_computed(values, "fee_cents", expected)
    if not creating(values):
        return
    if exhibition["status"] not in ("scheduled", "open"):
        raise ConflictError(f"exhibition is {exhibition['status']}")
    if layout["status"] != "available":
        raise ConflictError(f"layout is {layout['status']}")
    entered = store.count(
        "rail_entries",
        {"exhibition_id": exhibition["id"], "status": ("entered", "confirmed", "shown")},
    )
    if entered >= int(exhibition["capacity"]):
        raise ConflictError(f"exhibition is full at {exhibition['capacity']} layouts")
    same = store.count(
        "rail_entries",
        {
            "exhibition_id": exhibition["id"],
            "layout_id": layout["id"],
            "status": ("entered", "confirmed", "shown"),
        },
    )
    if same:
        raise ConflictError("layout is already entered in this exhibition")


def _check_session(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "running session")
    layout = store.get("rail_layouts", int(values["layout_id"]))
    if creating(values) and layout["status"] not in ("available", "in_store"):
        raise ConflictError(f"layout is {layout['status']}")
    if int(values["derailments"]) > int(values["trains_run"]):
        raise ValidationError("derailments cannot exceed trains run")
    expected = derailment_bp(int(values["derailments"]), int(values["trains_run"]))
    require_computed(values, "derailment_bp", expected)


def _check_fault(store: Store, values: Record) -> None:
    loco = store.get("rail_locomotives", int(values["locomotive_id"]))
    if creating(values) and loco["status"] == "retired":
        raise ConflictError("a retired locomotive takes no new faults")


LAYOUT_SPEC = spec(
    "rail_layouts",
    code=text(max_length=20),
    name=text(max_length=60),
    scale=text(choices=SCALES),
    gauge_mm=count(minimum=1, maximum=100),
    frontage_m=count(minimum=1, maximum=100),
    length_m=count(minimum=1, maximum=200),
    owner_name=text(),
    status=status("available", LAYOUT_STATUSES),
    unique=("code",),
    transitions={
        "available": ("in_store", "under_repair", "retired"),
        "in_store": ("available", "under_repair", "retired"),
        "under_repair": ("available", "in_store", "retired"),
    },
    validate=_check_layout,
)

LOCO_SPEC = spec(
    "rail_locomotives",
    code=text(max_length=20),
    name=text(max_length=60),
    layout_id=ref(),
    scale=text(choices=SCALES),
    power_kind=text(choices=POWER_KINDS),
    decoder_address=count(minimum=0, maximum=9_999),
    weight_grams=count(minimum=1, maximum=100_000),
    status=status("available", LOCO_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_layout", "under_repair", "retired"),
        "on_layout": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
    validate=_check_loco,
)

EXHIBITION_SPEC = spec(
    "rail_exhibitions",
    title=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    venue=text(max_length=80),
    capacity=count(minimum=1, maximum=500),
    base_fee_cents=money(),
    status=status("scheduled", EXHIBITION_STATUSES),
    transitions={
        "scheduled": ("open", "cancelled"),
        "open": ("closed", "cancelled"),
    },
    validate=_check_exhibition,
)

ENTRY_SPEC = spec(
    "rail_entries",
    exhibition_id=ref(),
    layout_id=ref(),
    operator_name=text(),
    operator_email=email("operator_email"),
    fee_cents=money(),
    status=status("entered", ENTRY_STATUSES),
    transitions={
        "entered": ("confirmed", "withdrawn"),
        "confirmed": ("shown", "withdrawn"),
    },
    validate=_check_entry,
)

SESSION_SPEC = recorded_spec(
    "rail_sessions",
    layout_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    operator_name=text(),
    trains_run=count(minimum=1, maximum=100_000),
    derailments=count(minimum=0, maximum=100_000),
    derailment_bp=count(minimum=0, maximum=10_000),
    validate=_check_session,
)

FAULT_SPEC = spec(
    "rail_faults",
    locomotive_id=ref(),
    reported_at=stamp(),
    reporter_name=text(),
    kind=text(choices=FAULT_KINDS),
    severity=text(choices=SEVERITIES),
    cost_cents=money(default=0),
    status=status("reported", FAULT_STATUSES),
    transitions={
        "reported": ("in_workshop", "written_off"),
        "in_workshop": ("resolved", "written_off"),
    },
    validate=_check_fault,
)

SPECS = specs_of(LAYOUT_SPEC, LOCO_SPEC, EXHIBITION_SPEC, ENTRY_SPEC, SESSION_SPEC, FAULT_SPEC)
