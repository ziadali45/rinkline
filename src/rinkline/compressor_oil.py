"""Compressor oil: analysis samples, top-ups, and oil changes.

Rules unique to this slice:
- Refrigeration compressors die slowly on bad oil. A sample is
  judged on three exact numbers: viscosity in tenths of a
  centistoke against the grade's nominal, total acid number in
  tenths of a milligram of KOH per gram, and water in parts per
  million. Any one past its limit moves the verdict from pass to
  watch; acid or water past the hard line means change the oil,
  however clean it looks in the sight glass.
- Stock is kept in exact millilitres per grade. A top-up draws
  the stock down inside the same transaction that records it, so
  the drum cannot be spent twice on paper, and a top-up of the
  wrong grade for the compressor is refused outright.
- An oil change states drained and filled millilitres and the
  disposal cost; drained oil is hazardous waste with a paper
  trail, so the contractor and cost are manager-only records.
- The catalogue and stock list name no one. Samples and top-ups
  are operator work; deliveries, changes, and the summary move
  money and need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

OIL_GRADES = ("iso_vg_46", "iso_vg_68", "iso_vg_100", "poe_32")
NOMINAL_VISCOSITY_TENTHS_CST = {
    "iso_vg_46": 460,
    "iso_vg_68": 680,
    "iso_vg_100": 1000,
    "poe_32": 320,
}
VISCOSITY_TOLERANCE_BPS = 1000
ACID_WATCH_TENTHS = 5
ACID_CHANGE_TENTHS = 10
WATER_WATCH_PPM = 100
WATER_CHANGE_PPM = 200


def viscosity_deviation_bps(grade: str, viscosity_tenths_cst: int) -> int:
    """Distance from the grade's nominal viscosity, in basis points."""
    if grade not in NOMINAL_VISCOSITY_TENTHS_CST:
        raise ValidationError(f"grade must be one of {', '.join(OIL_GRADES)}")
    nominal = NOMINAL_VISCOSITY_TENTHS_CST[grade]
    return abs(viscosity_tenths_cst - nominal) * 10_000 // nominal


def sample_verdict(grade: str, viscosity_tenths_cst: int, acid_tenths: int, water_ppm: int) -> str:
    """Pass, watch, or change, from the three stated numbers."""
    if min(viscosity_tenths_cst, acid_tenths, water_ppm) < 0:
        raise ValidationError("sample numbers cannot be negative")
    if acid_tenths >= ACID_CHANGE_TENTHS or water_ppm >= WATER_CHANGE_PPM:
        return "change"
    if (
        viscosity_deviation_bps(grade, viscosity_tenths_cst) > VISCOSITY_TOLERANCE_BPS
        or acid_tenths >= ACID_WATCH_TENTHS
        or water_ppm >= WATER_WATCH_PPM
    ):
        return "watch"
    return "pass"


STOCK_SPEC = spec(
    "oil_stocks",
    code=text(max_length=20),
    grade=text(choices=OIL_GRADES),
    stock_ml=count(maximum=10_000_000, default=0),
    status=status("in_use", ("in_use", "quarantined", "retired")),
    unique=("code",),
    transitions={
        "in_use": ("quarantined", "retired"),
        "quarantined": ("in_use", "retired"),
    },
)

SAMPLE_SPEC = recorded_spec(
    "oil_samples",
    compressor_code=text(max_length=20),
    grade=text(choices=OIL_GRADES),
    sampled_at=stamp(),
    viscosity_tenths_cst=count(minimum=50, maximum=3000),
    acid_tenths=count(maximum=100),
    water_ppm=count(maximum=10_000),
    verdict=text(choices=("pass", "watch", "change"), default="pass"),
    operator_name=text(max_length=80),
)

TOPUP_SPEC = recorded_spec(
    "oil_topups",
    stock_id=ref(),
    compressor_code=text(max_length=20),
    topped_at=stamp(),
    millilitres=count(minimum=1, maximum=1_000_000),
    operator_name=text(max_length=80),
)

DELIVERY_SPEC = recorded_spec(
    "oil_deliveries",
    stock_id=ref(),
    delivered_at=stamp(),
    millilitres=count(minimum=1, maximum=10_000_000),
    cost_cents=money(),
)

CHANGE_SPEC = recorded_spec(
    "oil_changes",
    stock_id=ref(),
    compressor_code=text(max_length=20),
    changed_at=stamp(),
    drained_ml=count(maximum=10_000_000),
    filled_ml=count(minimum=1, maximum=10_000_000),
    disposal_cost_cents=money(),
    contractor_name=text(max_length=80),
)

SPECS = specs_of(STOCK_SPEC, SAMPLE_SPEC, TOPUP_SPEC, DELIVERY_SPEC, CHANGE_SPEC)


# -- service layer ---------------------------------------------------
def register_stock(store: Store, code: str, grade: str, stock_ml: int) -> Record:
    """Register an oil drum of a stated grade and volume."""
    return store.add("oil_stocks", code=code, grade=grade, stock_ml=stock_ml)


def record_sample(
    store: Store,
    compressor_code: str,
    grade: str,
    sampled_at: str,
    viscosity_tenths_cst: int,
    acid_tenths: int,
    water_ppm: int,
    operator_name: str,
) -> Record:
    """Record an analysis sample; the verdict is computed, not claimed."""
    parse_ts(sampled_at, "sampled_at")
    verdict = sample_verdict(grade, viscosity_tenths_cst, acid_tenths, water_ppm)
    entry = store.add(
        "oil_samples",
        compressor_code=compressor_code,
        grade=grade,
        sampled_at=sampled_at,
        viscosity_tenths_cst=viscosity_tenths_cst,
        acid_tenths=acid_tenths,
        water_ppm=water_ppm,
        verdict=verdict,
        operator_name=operator_name,
    )
    entry["viscosity_deviation_bps"] = viscosity_deviation_bps(grade, viscosity_tenths_cst)
    return entry


def top_up(
    store: Store,
    stock_id: int,
    compressor_code: str,
    grade: str,
    topped_at: str,
    millilitres: int,
    operator_name: str,
) -> Record:
    """Top a compressor up from stock of the same grade only."""
    parse_ts(topped_at, "topped_at")
    with store.transaction():
        stock = store.get_in("oil_stocks", stock_id, ("in_use",), "oil stock")
        if stock["grade"] != grade:
            raise ConflictError(f"oil stock {stock['code']} is {stock['grade']}, not {grade}")
        if int(stock["stock_ml"]) < millilitres:
            raise ConflictError(f"oil stock {stock['code']} cannot cover {millilitres} ml")
        entry = store.add(
            "oil_topups",
            stock_id=stock_id,
            compressor_code=compressor_code,
            topped_at=topped_at,
            millilitres=millilitres,
            operator_name=operator_name,
        )
        remaining = int(stock["stock_ml"]) - millilitres
        store.patch("oil_stocks", stock_id, stock_ml=remaining)
    entry["stock_ml_after"] = remaining
    return entry


def deliver_oil(
    store: Store, stock_id: int, delivered_at: str, millilitres: int, cost_cents: int
) -> Record:
    """Deliver oil into stock at a stated cost (manager)."""
    parse_ts(delivered_at, "delivered_at")
    with store.transaction():
        stock = store.get_in("oil_stocks", stock_id, ("in_use", "quarantined"), "oil stock")
        entry = store.add(
            "oil_deliveries",
            stock_id=stock_id,
            delivered_at=delivered_at,
            millilitres=millilitres,
            cost_cents=cost_cents,
        )
        total = int(stock["stock_ml"]) + millilitres
        store.patch("oil_stocks", stock_id, stock_ml=total)
    entry["stock_ml_after"] = total
    entry["cost_per_litre_cents"] = cost_cents * 1000 // millilitres
    return entry


def change_oil(
    store: Store,
    stock_id: int,
    compressor_code: str,
    changed_at: str,
    drained_ml: int,
    filled_ml: int,
    disposal_cost_cents: int,
    contractor_name: str,
) -> Record:
    """Change a compressor's oil; fill draws stock, drain is costed."""
    parse_ts(changed_at, "changed_at")
    with store.transaction():
        stock = store.get_in("oil_stocks", stock_id, ("in_use",), "oil stock")
        if int(stock["stock_ml"]) < filled_ml:
            raise ConflictError(f"oil stock {stock['code']} cannot cover the fill")
        entry = store.add(
            "oil_changes",
            stock_id=stock_id,
            compressor_code=compressor_code,
            changed_at=changed_at,
            drained_ml=drained_ml,
            filled_ml=filled_ml,
            disposal_cost_cents=disposal_cost_cents,
            contractor_name=contractor_name,
        )
        remaining = int(stock["stock_ml"]) - filled_ml
        store.patch("oil_stocks", stock_id, stock_ml=remaining)
    entry["stock_ml_after"] = remaining
    entry["shortfall_ml"] = max(0, filled_ml - drained_ml)
    return entry


def oil_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Samples by verdict, volumes moved, and oil money over a window."""
    w = store.window(start, end)
    return {
        "samples": w.count("oil_samples", "sampled_at"),
        "samples_watch": w.count("oil_samples", "sampled_at", verdict="watch"),
        "samples_change": w.count("oil_samples", "sampled_at", verdict="change"),
        "topups": w.count("oil_topups", "topped_at"),
        "topup_ml": w.total("oil_topups", "millilitres", "topped_at"),
        "delivered_ml": w.total("oil_deliveries", "millilitres", "delivered_at"),
        "delivery_cost_cents": w.total("oil_deliveries", "cost_cents", "delivered_at"),
        "changes": w.count("oil_changes", "changed_at"),
        "drained_ml": w.total("oil_changes", "drained_ml", "changed_at"),
        "disposal_cost_cents": w.total("oil_changes", "disposal_cost_cents", "changed_at"),
        "stock_ml_on_hand": store.sum_field("oil_stocks", "stock_ml"),
        "stocks_by_grade": w.groups("oil_stocks", "grade", OIL_GRADES),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    oil_grades=OIL_GRADES,
    nominal_viscosity_tenths_cst=NOMINAL_VISCOSITY_TENTHS_CST,
    viscosity_tolerance_bps=VISCOSITY_TOLERANCE_BPS,
    acid_change_tenths=ACID_CHANGE_TENTHS,
    water_change_ppm=WATER_CHANGE_PPM,
)
list_stocks = commands.lister("oil_stocks", order="code", filters=("grade", "status"))
register = commands.delegate(register_stock, "code", "grade", "stock_ml:int=0")
sample = commands.delegate(
    record_sample,
    "compressor_code",
    "grade",
    "sampled_at",
    "viscosity_tenths_cst:int",
    "acid_tenths:int",
    "water_ppm:int",
    "operator_name",
)
topup = commands.delegate(
    top_up,
    "stock_id:int",
    "compressor_code",
    "grade",
    "topped_at",
    "millilitres:int",
    "operator_name",
)
delivery = commands.delegate(
    deliver_oil, "stock_id:int", "delivered_at", "millilitres:int", "cost_cents:int"
)
change = commands.delegate(
    change_oil,
    "stock_id:int",
    "compressor_code",
    "changed_at",
    "drained_ml:int",
    "filled_ml:int",
    "disposal_cost_cents:int",
    "contractor_name",
)
summary = commands.delegate(oil_summary, "window")

COMMANDS = commands.registry(
    "compressoroil",
    ("catalogue", "Oil grades, nominal viscosity, limits.", catalogue),
    ("stocks", "Oil stock drums.", list_stocks),
    ("register", "Register an oil drum (manager).", register),
    ("sample", "Record an oil analysis sample.", sample),
    ("top-up", "Top a compressor up from stock.", topup),
    ("deliver", "Deliver oil into stock (manager).", delivery),
    ("change", "Change compressor oil (manager).", change),
    ("summary", "Compressor oil summary (manager).", summary),
)
