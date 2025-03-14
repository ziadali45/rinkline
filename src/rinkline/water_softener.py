"""Water softener: resin, hardness, salt, and regeneration.

Rules unique to this slice:
- Flood water and boiler feed both hate hardness. Inlet hardness
  is stated in milligrams per litre as calcium carbonate, and the
  resin bed has a stated exchange capacity in grams of hardness;
  the litres it can soften between regenerations is arithmetic.
- Outlet hardness above 20 mg/L means the bed is exhausted or
  channelling. The reading is recorded either way, but a softener
  in breakthrough cannot be reported as protecting the plant.
- Regeneration consumes salt in exact grams and water in litres,
  both counted, because a softener that regenerates nightly on a
  timer wastes both while one that never regenerates scales the
  heat exchangers it was bought to protect.
- Salt stock is weighed, not eyeballed: deliveries add kilograms,
  regenerations draw grams, and the low-salt flag trips at a
  stated reserve so the brine tank never runs dry unnoticed.
- The catalogue and unit list are viewer-safe. Readings and
  regenerations need an operator; commissioning, salt money,
  and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

RESIN_KINDS = ("cation_standard", "cation_fine_mesh", "mixed_bed_polish")
BREAKTHROUGH_MG_L = 20
SALT_RESERVE_GRAMS = 25_000
REGEN_SALT_GRAMS = 4_500
REGEN_WATER_LITRES = 180


def litres_between_regens(capacity_grams: int, inlet_mg_l: int) -> int:
    """Litres a bed softens before its exchange capacity is spent."""
    if capacity_grams <= 0:
        raise ValidationError("capacity_grams must be positive")
    if inlet_mg_l <= 0 or inlet_mg_l > 1000:
        raise ValidationError("inlet_mg_l must sit between 1 and 1000")
    return capacity_grams * 1000 // inlet_mg_l


def removal_bps(inlet_mg_l: int, outlet_mg_l: int) -> int:
    """Hardness removed, in basis points of the inlet value."""
    if inlet_mg_l <= 0:
        raise ValidationError("inlet_mg_l must be positive")
    if outlet_mg_l < 0 or outlet_mg_l > inlet_mg_l:
        raise ValidationError("outlet_mg_l cannot pass inlet_mg_l")
    return (inlet_mg_l - outlet_mg_l) * 10_000 // inlet_mg_l


def in_breakthrough(outlet_mg_l: int) -> bool:
    """True when outlet hardness says the bed is exhausted."""
    return outlet_mg_l > BREAKTHROUGH_MG_L


SOFTENER_SPEC = spec(
    "water_softeners",
    code=text(max_length=20),
    resin=text(choices=RESIN_KINDS),
    capacity_grams=count(minimum=100, maximum=1_000_000),
    salt_stock_grams=count(maximum=10_000_000, default=0),
    status=status("in_service", ("in_service", "breakthrough", "bypassed", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("breakthrough", "bypassed", "retired"),
        "breakthrough": ("in_service", "bypassed", "retired"),
        "bypassed": ("in_service", "retired"),
    },
)

READING_SPEC = spec(
    "softener_readings",
    softener_id=ref(),
    read_at=stamp(),
    inlet_mg_l=count(minimum=1, maximum=1000),
    outlet_mg_l=count(maximum=1000),
    litres_since_regen=count(maximum=10_000_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

REGEN_SPEC = spec(
    "softener_regenerations",
    softener_id=ref(),
    regenerated_at=stamp(),
    salt_grams=count(minimum=1, maximum=100_000),
    water_litres=count(minimum=1, maximum=10_000),
    operator_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SALT_SPEC = spec(
    "softener_salt_deliveries",
    softener_id=ref(),
    delivered_at=stamp(),
    kilograms=count(minimum=1, maximum=5000),
    cost_cents=money(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (SOFTENER_SPEC, READING_SPEC, REGEN_SPEC, SALT_SPEC)}


# -- service layer ---------------------------------------------------
def commission_softener(
    store: Store, code: str, resin: str, capacity_grams: int, salt_stock_grams: int
) -> Record:
    """Commission a softener with a weighed salt stock."""
    return store.create(
        "water_softeners",
        {
            "code": code,
            "resin": resin,
            "capacity_grams": capacity_grams,
            "salt_stock_grams": salt_stock_grams,
        },
    )


def record_reading(
    store: Store,
    softener_id: int,
    read_at: str,
    inlet_mg_l: int,
    outlet_mg_l: int,
    litres_since_regen: int,
) -> Record:
    """Record hardness; breakthrough moves the unit's status."""
    parse_ts(read_at, "read_at")
    removal = removal_bps(inlet_mg_l, outlet_mg_l)
    with store.transaction():
        unit = store.get("water_softeners", softener_id)
        if unit["status"] in ("bypassed", "retired"):
            raise ConflictError(f"softener {unit['code']} is {unit['status']}")
        entry = store.create(
            "softener_readings",
            {
                "softener_id": softener_id,
                "read_at": read_at,
                "inlet_mg_l": inlet_mg_l,
                "outlet_mg_l": outlet_mg_l,
                "litres_since_regen": litres_since_regen,
            },
        )
        target = "breakthrough" if in_breakthrough(outlet_mg_l) else "in_service"
        if unit["status"] != target:
            store.update("water_softeners", softener_id, {"status": target})
    entry["removal_bps"] = removal
    entry["breakthrough"] = in_breakthrough(outlet_mg_l)
    entry["litres_between_regens"] = litres_between_regens(int(unit["capacity_grams"]), inlet_mg_l)
    return entry


def regenerate(store: Store, softener_id: int, regenerated_at: str, operator_name: str) -> Record:
    """Regenerate the bed, drawing stated salt and water."""
    parse_ts(regenerated_at, "regenerated_at")
    with store.transaction():
        unit = store.get("water_softeners", softener_id)
        if unit["status"] in ("bypassed", "retired"):
            raise ConflictError(f"softener {unit['code']} is {unit['status']}")
        if int(unit["salt_stock_grams"]) < REGEN_SALT_GRAMS:
            raise ConflictError(f"softener {unit['code']} salt stock cannot cover a regeneration")
        entry = store.create(
            "softener_regenerations",
            {
                "softener_id": softener_id,
                "regenerated_at": regenerated_at,
                "salt_grams": REGEN_SALT_GRAMS,
                "water_litres": REGEN_WATER_LITRES,
                "operator_name": operator_name,
            },
        )
        stock = int(unit["salt_stock_grams"]) - REGEN_SALT_GRAMS
        store.update(
            "water_softeners",
            softener_id,
            {"salt_stock_grams": stock, "status": "in_service"},
        )
    entry["salt_stock_grams_after"] = stock
    entry["salt_low"] = stock < SALT_RESERVE_GRAMS
    return entry


def deliver_salt(
    store: Store, softener_id: int, delivered_at: str, kilograms: int, cost_cents: int
) -> Record:
    """Deliver salt by the kilogram; stock rises in grams."""
    parse_ts(delivered_at, "delivered_at")
    with store.transaction():
        unit = store.get("water_softeners", softener_id)
        if unit["status"] == "retired":
            raise ConflictError(f"softener {unit['code']} is retired")
        entry = store.create(
            "softener_salt_deliveries",
            {
                "softener_id": softener_id,
                "delivered_at": delivered_at,
                "kilograms": kilograms,
                "cost_cents": cost_cents,
            },
        )
        stock = int(unit["salt_stock_grams"]) + kilograms * 1000
        store.update("water_softeners", softener_id, {"salt_stock_grams": stock})
    entry["salt_stock_grams_after"] = stock
    entry["cost_per_kg_cents"] = cost_cents // kilograms
    return entry


def softener_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Readings, regenerations, and salt money over a window."""
    return {
        "readings": store.count_between("softener_readings", "read_at", start, end),
        "breakthrough_readings": sum(
            1
            for row in store.between("softener_readings", "read_at", start, end)
            if int(row["outlet_mg_l"]) > BREAKTHROUGH_MG_L
        ),
        "regenerations": store.count_between(
            "softener_regenerations", "regenerated_at", start, end
        ),
        "salt_used_grams": store.sum_between(
            "softener_regenerations", "salt_grams", "regenerated_at", start, end
        ),
        "regen_water_litres": store.sum_between(
            "softener_regenerations", "water_litres", "regenerated_at", start, end
        ),
        "salt_delivered_kg": store.sum_between(
            "softener_salt_deliveries", "kilograms", "delivered_at", start, end
        ),
        "salt_cost_cents": store.sum_between(
            "softener_salt_deliveries", "cost_cents", "delivered_at", start, end
        ),
        "units_by_status": store.group_counts(
            "water_softeners",
            "status",
            choices=("in_service", "breakthrough", "bypassed", "retired"),
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    resin_kinds=RESIN_KINDS,
    breakthrough_mg_l=BREAKTHROUGH_MG_L,
    salt_reserve_grams=SALT_RESERVE_GRAMS,
    regen_salt_grams=REGEN_SALT_GRAMS,
    regen_water_litres=REGEN_WATER_LITRES,
)
list_units = commands.lister("water_softeners", order="code", filters=("resin", "status"))
commission = commands.delegate(
    commission_softener, "code", "resin", "capacity_grams:int", "salt_stock_grams:int=0"
)
reading = commands.delegate(
    record_reading,
    "softener_id:int",
    "read_at",
    "inlet_mg_l:int",
    "outlet_mg_l:int",
    "litres_since_regen:int",
)
regen = commands.delegate(regenerate, "softener_id:int", "regenerated_at", "operator_name")
salt = commands.delegate(
    deliver_salt, "softener_id:int", "delivered_at", "kilograms:int", "cost_cents:int"
)
summary = commands.delegate(softener_summary, "window")

COMMANDS = commands.registry(
    "softener",
    ("catalogue", "Resins, breakthrough line, regen draw.", catalogue),
    ("units", "Water softener units.", list_units),
    ("commission", "Commission a softener (manager).", commission),
    ("reading", "Record inlet and outlet hardness.", reading),
    ("regenerate", "Regenerate the resin bed.", regen),
    ("salt-deliver", "Deliver salt (manager).", salt),
    ("summary", "Water softener summary (manager).", summary),
)
