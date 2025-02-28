"""Skate boot oven: heat moulding, stretch, and punch work.

Rules unique to this slice:
- Heat-mouldable boots bake at a stated temperature for a stated
  time by shell material. Carbon shells bake cooler and shorter
  than composite; the recipe is catalogue arithmetic in tenths
  of a degree and exact minutes, never "until it feels soft".
- A boot comes out of the oven and is laced tight while it
  cools. The cool-down is timed in minutes and the fitting is
  not complete until it elapses, because a boot walked in warm
  moulds to the walk, not to the foot.
- Stretch and punch work moves the shell by exact millimetres
  at a named spot (forefoot, ankle bone, toe box). Past five
  millimetres the shell thins and cracks, so the press refuses.
- Re-bakes are counted. A shell baked more than three times
  loses its memory and its warranty, and the fourth bake is
  refused with the count named.
- The catalogue and oven list are viewer-safe. Bakes and press
  work need an operator; oven commissioning, fees, and the
  summary (which names customers) need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

SHELL_MATERIALS = ("carbon", "composite", "thermoplastic", "leather")
# Bake recipe by material: (tenths of a degree C, minutes).
BAKE_RECIPE = {
    "carbon": (800, 6),
    "composite": (850, 8),
    "thermoplastic": (900, 10),
    "leather": (700, 12),
}
PUNCH_SPOTS = ("forefoot", "ankle_bone", "toe_box", "heel_pocket", "instep")
MAX_PUNCH_MM = 5
MAX_BAKES = 3
COOLDOWN_MINUTES = 15
BAKE_FEE_CENTS = 2500
PUNCH_FEE_CENTS = 1200


def bake_recipe(material: str) -> tuple[int, int]:
    """Oven temperature in tenths and minutes for a shell."""
    try:
        return BAKE_RECIPE[material]
    except KeyError:
        raise ValidationError(f"material must be one of {', '.join(SHELL_MATERIALS)}") from None


def ready_at(baked_at: str) -> str:
    """When a baked boot may be walked in, after cool-down."""
    return format_ts(parse_ts(baked_at, "baked_at") + timedelta(minutes=COOLDOWN_MINUTES))


def punch_ok(spot: str, millimetres: int) -> bool:
    """True when a punch stays inside the shell's safe movement."""
    if spot not in PUNCH_SPOTS:
        raise ValidationError(f"spot must be one of {', '.join(PUNCH_SPOTS)}")
    return 1 <= millimetres <= MAX_PUNCH_MM


OVEN_SPEC = spec(
    "boot_ovens",
    code=text(max_length=20),
    max_tenths_c=count(minimum=500, maximum=1200),
    status=status("ready", ("ready", "heating", "fault", "retired")),
    unique=("code",),
    transitions={
        "ready": ("heating", "fault", "retired"),
        "heating": ("ready", "fault"),
        "fault": ("ready", "retired"),
    },
)

BAKE_SPEC = spec(
    "boot_bakes",
    oven_id=ref(),
    customer_name=text(max_length=80),
    material=text(choices=SHELL_MATERIALS),
    bake_number=count(minimum=1, maximum=10),
    temp_tenths_c=count(minimum=500, maximum=1200),
    minutes=count(minimum=1, maximum=60),
    baked_at=stamp(),
    fee_cents=money(default=BAKE_FEE_CENTS),
    status=status("cooling", ("cooling", "fitted", "void")),
    transitions={"cooling": ("fitted", "void")},
)

PUNCH_SPEC = spec(
    "boot_punches",
    customer_name=text(max_length=80),
    spot=text(choices=PUNCH_SPOTS),
    millimetres=count(minimum=1, maximum=20),
    pressed_at=stamp(),
    fee_cents=money(default=PUNCH_FEE_CENTS),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (OVEN_SPEC, BAKE_SPEC, PUNCH_SPEC)}


# -- service layer ---------------------------------------------------
def add_oven(store: Store, code: str, max_tenths_c: int) -> Record:
    """Add a boot oven with its stated ceiling temperature."""
    return store.create("boot_ovens", {"code": code, "max_tenths_c": max_tenths_c})


def bake_boots(
    store: Store,
    oven_id: int,
    customer_name: str,
    material: str,
    bake_number: int,
    baked_at: str,
) -> Record:
    """Bake a pair of boots to the material's exact recipe."""
    parse_ts(baked_at, "baked_at")
    temp, minutes = bake_recipe(material)
    if bake_number > MAX_BAKES:
        raise ConflictError(f"bake {bake_number} passes the {MAX_BAKES}-bake shell limit")
    with store.transaction():
        oven = store.get_in("boot_ovens", oven_id, ("ready",), "boot oven")
        if temp > int(oven["max_tenths_c"]):
            raise ConflictError(f"oven {oven['code']} cannot reach {temp} tenths C")
        entry = store.create(
            "boot_bakes",
            {
                "oven_id": oven_id,
                "customer_name": customer_name,
                "material": material,
                "bake_number": bake_number,
                "temp_tenths_c": temp,
                "minutes": minutes,
                "baked_at": baked_at,
                "fee_cents": BAKE_FEE_CENTS,
            },
        )
    entry["ready_at"] = ready_at(baked_at)
    entry["bakes_remaining"] = MAX_BAKES - bake_number
    return entry


def fit_boots(store: Store, bake_id: int, fitted_at: str) -> Record:
    """Fit baked boots once the cool-down has fully elapsed."""
    fitted = parse_ts(fitted_at, "fitted_at")
    bake = store.get("boot_bakes", bake_id)
    if fitted < parse_ts(ready_at(str(bake["baked_at"]))):
        raise ConflictError(f"boots cool until {ready_at(str(bake['baked_at']))}")
    return store.transition("boot_bakes", bake_id, "fitted")


def punch_boot(
    store: Store, customer_name: str, spot: str, millimetres: int, pressed_at: str
) -> Record:
    """Punch a shell spot out by exact millimetres."""
    parse_ts(pressed_at, "pressed_at")
    if not punch_ok(spot, millimetres):
        raise ConflictError(f"punch of {millimetres} mm passes the {MAX_PUNCH_MM} mm shell limit")
    entry = store.create(
        "boot_punches",
        {
            "customer_name": customer_name,
            "spot": spot,
            "millimetres": millimetres,
            "pressed_at": pressed_at,
            "fee_cents": PUNCH_FEE_CENTS,
        },
    )
    entry["max_punch_mm"] = MAX_PUNCH_MM
    return entry


def oven_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bakes, punches, and fees over a window."""
    return {
        "bakes": store.count_between("boot_bakes", "baked_at", start, end),
        "bake_fees_cents": store.sum_between("boot_bakes", "fee_cents", "baked_at", start, end),
        "bakes_by_material": store.group_counts(
            "boot_bakes", "material", window=("baked_at", start, end), choices=SHELL_MATERIALS
        ),
        "punches": store.count_between("boot_punches", "pressed_at", start, end),
        "punch_fees_cents": store.sum_between(
            "boot_punches", "fee_cents", "pressed_at", start, end
        ),
        "punches_by_spot": store.group_counts(
            "boot_punches", "spot", window=("pressed_at", start, end), choices=PUNCH_SPOTS
        ),
        "ovens_ready": store.count("boot_ovens", {"status": "ready"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    shell_materials=SHELL_MATERIALS,
    bake_recipe={name: list(recipe) for name, recipe in BAKE_RECIPE.items()},
    punch_spots=PUNCH_SPOTS,
    max_punch_mm=MAX_PUNCH_MM,
    max_bakes=MAX_BAKES,
    cooldown_minutes=COOLDOWN_MINUTES,
)
list_ovens = commands.lister("boot_ovens", order="code", filters=("status",))
add = commands.delegate(add_oven, "code", "max_tenths_c:int")
bake = commands.delegate(
    bake_boots, "oven_id:int", "customer_name", "material", "bake_number:int", "baked_at"
)
fit = commands.delegate(fit_boots, "id:int", "fitted_at")
punch = commands.delegate(punch_boot, "customer_name", "spot", "millimetres:int", "pressed_at")
summary = commands.delegate(oven_summary, "window")

COMMANDS = commands.registry(
    "bootoven",
    ("catalogue", "Materials, bake recipes, punch spots.", catalogue),
    ("ovens", "Boot ovens.", list_ovens),
    ("add", "Add a boot oven (manager).", add),
    ("bake", "Bake boots to recipe.", bake),
    ("fit", "Fit boots after cool-down.", fit),
    ("punch", "Punch a shell spot.", punch),
    ("summary", "Boot oven summary (manager).", summary),
)
