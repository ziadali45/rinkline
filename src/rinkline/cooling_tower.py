"""Cooling tower: cycles of concentration, blowdown, and dosing.

Rules unique to this slice:
- Evaporation leaves salts behind, so tower water concentrates.
  Cycles of concentration are stated in tenths — basin conductivity
  over make-up conductivity, both in microsiemens per centimetre —
  and running past five cycles scales the condenser tubes the
  tower exists to cool. The reading is recorded either way; an
  over-cycled tower is flagged, not filed as healthy.
- Blowdown is the deliberate bleed that holds cycles down. For a
  stated evaporation loss the bleed that holds a target cycle
  count is arithmetic, in exact litres, so water use can be
  checked against the meter instead of estimated.
- Approach — leaving-water temperature minus wet-bulb, in tenths
  of a degree — says whether the fill still works. An approach
  wider than 7.0 C at design flow means fouled fill or a dead fan,
  whatever the basin level claims.
- Biocide and inhibitor are dosed in exact millilitres and costed
  in cents by a manager; a tower taken out of service refuses
  readings and doses until it is returned, so a drained basin
  cannot accumulate a paper history.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

TOWER_KINDS = ("open_circuit", "closed_circuit", "adiabatic")
MAX_CYCLES_TENTHS = 50
MAX_APPROACH_TENTHS_C = 70
CHEMICAL_KINDS = ("biocide", "inhibitor", "dispersant", "acid")


def cycles_tenths(basin_us_cm: int, makeup_us_cm: int) -> int:
    """Cycles of concentration in tenths, from conductivities."""
    if makeup_us_cm <= 0:
        raise ValidationError("makeup_us_cm must be positive")
    if basin_us_cm < makeup_us_cm:
        raise ValidationError("basin_us_cm cannot sit below makeup_us_cm")
    return basin_us_cm * 10 // makeup_us_cm


def blowdown_litres(evaporation_litres: int, target_cycles_tenths: int) -> int:
    """Bleed litres holding ``target`` cycles for stated evaporation.

    Salt balance: blowdown = evaporation / (cycles - 1). At or
    below one cycle no finite bleed holds the target, so the
    request is refused rather than answered with a fantasy number.
    """
    if evaporation_litres < 0:
        raise ValidationError("evaporation_litres cannot be negative")
    if target_cycles_tenths <= 10:
        raise ValidationError("target_cycles_tenths must pass 10 (one cycle)")
    return evaporation_litres * 10 // (target_cycles_tenths - 10)


def approach_ok(leaving_tenths_c: int, wet_bulb_tenths_c: int) -> bool:
    """True when the approach sits inside the fill's design band."""
    return 0 <= leaving_tenths_c - wet_bulb_tenths_c <= MAX_APPROACH_TENTHS_C


TOWER_SPEC = spec(
    "cooling_towers",
    code=text(max_length=20),
    kind=text(choices=TOWER_KINDS),
    basin_litres=count(minimum=100, maximum=1_000_000),
    design_flow_litres_min=count(minimum=10, maximum=100_000),
    status=status("in_service", ("in_service", "over_cycled", "out_of_service", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("over_cycled", "out_of_service", "retired"),
        "over_cycled": ("in_service", "out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
)

READING_SPEC = recorded_spec(
    "tower_readings",
    tower_id=ref(),
    read_at=stamp(),
    basin_us_cm=count(minimum=1, maximum=20_000),
    makeup_us_cm=count(minimum=1, maximum=20_000),
    leaving_tenths_c=count(minimum=-100, maximum=800),
    wet_bulb_tenths_c=count(minimum=-200, maximum=600),
    blowdown_litres=count(maximum=1_000_000),
    cycles_tenths=count(maximum=500, default=0),
    passed=count(maximum=1, default=0),
)

DOSE_SPEC = recorded_spec(
    "tower_chemical_doses",
    tower_id=ref(),
    dosed_at=stamp(),
    chemical=text(choices=CHEMICAL_KINDS),
    millilitres=count(minimum=1, maximum=1_000_000),
    cost_cents=money(),
)

CLEAN_SPEC = recorded_spec(
    "tower_basin_cleans",
    tower_id=ref(),
    cleaned_at=stamp(),
    sediment_kg=count(maximum=10_000),
    contractor_name=text(max_length=80),
    cost_cents=money(),
)

SPECS = specs_of(TOWER_SPEC, READING_SPEC, DOSE_SPEC, CLEAN_SPEC)


# -- service layer ---------------------------------------------------
def commission_tower(
    store: Store, code: str, kind: str, basin_litres: int, design_flow_litres_min: int
) -> Record:
    """Commission a tower with its basin and design flow stated."""
    return store.add(
        "cooling_towers",
        code=code,
        kind=kind,
        basin_litres=basin_litres,
        design_flow_litres_min=design_flow_litres_min,
    )


def record_reading(
    store: Store,
    tower_id: int,
    read_at: str,
    basin_us_cm: int,
    makeup_us_cm: int,
    leaving_tenths_c: int,
    wet_bulb_tenths_c: int,
    blowdown: int,
) -> Record:
    """Record conductivities and approach; over-cycling flags the tower."""
    parse_ts(read_at, "read_at")
    cycles = cycles_tenths(basin_us_cm, makeup_us_cm)
    passed = cycles <= MAX_CYCLES_TENTHS and approach_ok(leaving_tenths_c, wet_bulb_tenths_c)
    with store.transaction():
        tower = store.get_in(
            "cooling_towers", tower_id, ("in_service", "over_cycled"), "cooling tower"
        )
        entry = store.add(
            "tower_readings",
            tower_id=tower_id,
            read_at=read_at,
            basin_us_cm=basin_us_cm,
            makeup_us_cm=makeup_us_cm,
            leaving_tenths_c=leaving_tenths_c,
            wet_bulb_tenths_c=wet_bulb_tenths_c,
            blowdown_litres=blowdown,
            cycles_tenths=cycles,
            passed=1 if passed else 0,
        )
        target = "in_service" if cycles <= MAX_CYCLES_TENTHS else "over_cycled"
        if tower["status"] != target:
            store.transition("cooling_towers", tower_id, target)
    entry["approach_tenths_c"] = leaving_tenths_c - wet_bulb_tenths_c
    return entry


def dose_chemical(
    store: Store, tower_id: int, dosed_at: str, chemical: str, millilitres: int, cost_cents: int
) -> Record:
    """Dose a stated chemical volume at a stated cost (manager)."""
    parse_ts(dosed_at, "dosed_at")
    with store.transaction():
        store.get_in("cooling_towers", tower_id, ("in_service", "over_cycled"), "cooling tower")
        entry = store.add(
            "tower_chemical_doses",
            tower_id=tower_id,
            dosed_at=dosed_at,
            chemical=chemical,
            millilitres=millilitres,
            cost_cents=cost_cents,
        )
    entry["cost_per_litre_cents"] = cost_cents * 1000 // millilitres
    return entry


def clean_basin(
    store: Store,
    tower_id: int,
    cleaned_at: str,
    sediment_kg: int,
    contractor_name: str,
    cost_cents: int,
) -> Record:
    """Clean the basin while out of service; sediment is weighed."""
    parse_ts(cleaned_at, "cleaned_at")
    with store.transaction():
        store.get_in("cooling_towers", tower_id, ("out_of_service",), "cooling tower")
        entry = store.add(
            "tower_basin_cleans",
            tower_id=tower_id,
            cleaned_at=cleaned_at,
            sediment_kg=sediment_kg,
            contractor_name=contractor_name,
            cost_cents=cost_cents,
        )
    return entry


def set_tower_status(store: Store, tower_id: int, target: str, at: str) -> Record:
    """Take a tower out of service, return it, or retire it."""
    parse_ts(at, "at")
    if target not in ("in_service", "out_of_service", "retired"):
        raise ValidationError("target must be in_service, out_of_service, or retired")
    if target == "in_service":
        tower = store.get("cooling_towers", tower_id)
        latest = store.latest("tower_readings", where={"tower_id": tower_id}, order="read_at")
        if tower["status"] == "over_cycled" and latest is not None:
            raise ConflictError("over-cycled tower returns only on a passing reading")
    return store.transition("cooling_towers", tower_id, target)


def tower_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Readings, blowdown, chemical and cleaning money over a window."""
    w = store.window(start, end)
    return {
        "readings": w.count("tower_readings", "read_at"),
        "readings_failed": w.count("tower_readings", "read_at", passed=0),
        "blowdown_litres": w.total("tower_readings", "blowdown_litres", "read_at"),
        "doses": w.count("tower_chemical_doses", "dosed_at"),
        "chemical_ml": w.total("tower_chemical_doses", "millilitres", "dosed_at"),
        "chemical_cost_cents": w.total("tower_chemical_doses", "cost_cents", "dosed_at"),
        "basin_cleans": w.count("tower_basin_cleans", "cleaned_at"),
        "sediment_kg": w.total("tower_basin_cleans", "sediment_kg", "cleaned_at"),
        "clean_cost_cents": w.total("tower_basin_cleans", "cost_cents", "cleaned_at"),
        "towers_by_status": w.groups(
            "cooling_towers",
            "status",
            ("in_service", "over_cycled", "out_of_service", "retired"),
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    tower_kinds=TOWER_KINDS,
    chemical_kinds=CHEMICAL_KINDS,
    max_cycles_tenths=MAX_CYCLES_TENTHS,
    max_approach_tenths_c=MAX_APPROACH_TENTHS_C,
)
list_towers = commands.lister("cooling_towers", order="code", filters=("kind", "status"))
blowdown_quote = commands.calculator(
    blowdown_litres, "evaporation_litres:int", "target_cycles_tenths:int"
)
commission = commands.delegate(
    commission_tower, "code", "kind", "basin_litres:int", "design_flow_litres_min:int"
)
reading = commands.delegate(
    record_reading,
    "tower_id:int",
    "read_at",
    "basin_us_cm:int",
    "makeup_us_cm:int",
    "leaving_tenths_c:int",
    "wet_bulb_tenths_c:int",
    "blowdown:int",
)
dose = commands.delegate(
    dose_chemical, "tower_id:int", "dosed_at", "chemical", "millilitres:int", "cost_cents:int"
)
clean = commands.delegate(
    clean_basin,
    "tower_id:int",
    "cleaned_at",
    "sediment_kg:int",
    "contractor_name",
    "cost_cents:int",
)
tower_status = commands.delegate(set_tower_status, "id:int", "target", "at")
summary = commands.delegate(tower_summary, "window")

COMMANDS = commands.registry(
    "coolingtower",
    ("catalogue", "Tower kinds, cycle and approach limits.", catalogue),
    ("towers", "Cooling towers.", list_towers),
    ("blowdown-quote", "Blowdown litres for a target cycle count.", blowdown_quote),
    ("commission", "Commission a tower (manager).", commission),
    ("reading", "Record conductivities and approach.", reading),
    ("dose", "Dose treatment chemical (manager).", dose),
    ("clean", "Clean a drained basin (manager).", clean),
    ("tower-status", "Out of service, return, or retire.", tower_status),
    ("summary", "Cooling tower summary (manager).", summary),
)
