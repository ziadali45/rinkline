"""Calligraphy studio: nibs, ink batches, and commissions.

A nib carries a stroke budget by kind and retires in the same
transaction that crosses it. Ink strength is pigment per litre
against the studio target in basis points; a batch under the
usable floor is marked weak at mixing, and dilution water is
ceiling-rounded so ink never overshoots thin. Commission fees
derive from letters, script rate, and sheets. Client names make
the commission register manager-only; strokes, mixing, and
delivery are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of

NIB_KINDS = ("pointed", "broad", "brush", "ruling")
STROKE_BUDGET = {"pointed": 40_000, "broad": 90_000, "brush": 25_000, "ruling": 120_000}
WIDTH_RANGE_TENTHS_MM = {"pointed": (1, 12), "broad": (8, 60), "brush": (10, 80), "ruling": (2, 20)}
INK_COLOURS = ("iron_gall", "walnut", "sepia", "indigo", "vermilion")
TARGET_GRAMS_PER_LITRE = 45
USABLE_FLOOR_BP = 8_000
SCRIPTS = ("copperplate", "italic", "gothic", "uncial", "spencerian")
CENTS_PER_LETTER = {"copperplate": 9, "italic": 6, "gothic": 11, "uncial": 8, "spencerian": 10}
SHEET_CENTS = 140
MIN_LETTERS = 10


def wear_bp(kind: str, strokes_used: int) -> int:
    """Nib wear in basis points of its kind's stroke budget."""
    if kind not in STROKE_BUDGET:
        raise ValidationError(f"kind must be one of {', '.join(NIB_KINDS)}: {kind!r}")
    if strokes_used < 0:
        raise ValidationError("strokes_used cannot be negative")
    return strokes_used * 10_000 // STROKE_BUDGET[kind]


def ink_strength_bp(pigment_grams: int, water_ml: int) -> int:
    """Pigment loading against the studio target, in basis points."""
    if pigment_grams < 1:
        raise ValidationError("pigment_grams must be positive")
    if water_ml < 1:
        raise ValidationError("water_ml must be positive")
    # One exact integer fraction: g/L scaled to bp of target.
    return pigment_grams * 10_000_000 // (water_ml * TARGET_GRAMS_PER_LITRE)


def dilution_water_ml(pigment_grams: int, water_ml: int) -> int:
    """Water to add to land exactly on target, ceiling-rounded.

    The ceiling lands the batch at or a hair under target:
    thin ink can be re-pigmented, flooded paper cannot.
    """
    if ink_strength_bp(pigment_grams, water_ml) <= 10_000:
        return 0
    target_ml = -(-pigment_grams * 1_000 // TARGET_GRAMS_PER_LITRE)
    return target_ml - water_ml


def commission_fee_cents(script: str, letters: int, sheets: int) -> int:
    """Fee from script rate per letter plus paper sheets."""
    if script not in CENTS_PER_LETTER:
        raise ValidationError(f"script must be one of {', '.join(SCRIPTS)}: {script!r}")
    if letters < MIN_LETTERS:
        raise ValidationError(f"letters must be at least {MIN_LETTERS}")
    if sheets < 1:
        raise ValidationError("sheets must be positive")
    return letters * CENTS_PER_LETTER[script] + sheets * SHEET_CENTS


def _check_nib(_store: Store, values: Record) -> None:
    kind = str(values["kind"])
    low, high = WIDTH_RANGE_TENTHS_MM[kind]
    if not low <= int(values["width_tenths_mm"]) <= high:
        raise ValidationError(f"{kind} width must be {low}-{high} tenths of a millimetre")
    if int(values["strokes_used"]) > STROKE_BUDGET[kind] and values["status"] == "in_use":
        raise ValidationError("a nib past its stroke budget cannot stay in use")


def _check_ink(_store: Store, values: Record) -> None:
    require_computed(
        values,
        "strength_bp",
        ink_strength_bp(int(values["pigment_grams"]), int(values["water_ml"])),
    )
    if values["status"] == "usable" and int(values["strength_bp"]) < USABLE_FLOOR_BP:
        raise ValidationError("ink below the usable floor cannot be marked usable")


def _check_commission(_store: Store, values: Record) -> None:
    require_computed(
        values,
        "fee_cents",
        commission_fee_cents(str(values["script"]), int(values["letters"]), int(values["sheets"])),
    )
    if creating(values):
        parse_ts(str(values["due_at"]), "due_at")


NIB_SPEC = spec(
    "calligraphy_nibs",
    code=text(max_length=20),
    kind=text(choices=NIB_KINDS),
    width_tenths_mm=count(minimum=1, maximum=200),
    strokes_used=count(maximum=1_000_000, default=0),
    status=status("in_use", ("in_use", "retired")),
    unique=("code",),
    transitions={"in_use": ("retired",)},
    validate=_check_nib,
)

INK_SPEC = spec(
    "calligraphy_ink_batches",
    code=text(max_length=20),
    colour=text(choices=INK_COLOURS),
    pigment_grams=count(minimum=1, maximum=100_000),
    water_ml=count(minimum=1, maximum=1_000_000),
    strength_bp=count(maximum=1_000_000),
    mixed_at=stamp(),
    status=status("usable", ("usable", "weak", "discarded")),
    unique=("code",),
    transitions={"usable": ("discarded",), "weak": ("discarded",)},
    validate=_check_ink,
)

COMMISSION_SPEC = spec(
    "calligraphy_commissions",
    client_name=text(max_length=80),
    script=text(choices=SCRIPTS),
    letters=count(minimum=MIN_LETTERS, maximum=1_000_000),
    sheets=count(minimum=1, maximum=10_000),
    fee_cents=money(),
    due_at=stamp(),
    delivered_at=stamp(required=False),
    status=status("quoted", ("quoted", "accepted", "delivered", "cancelled")),
    transitions={"quoted": ("accepted", "cancelled"), "accepted": ("delivered", "cancelled")},
    validate=_check_commission,
)

SPECS = specs_of(NIB_SPEC, INK_SPEC, COMMISSION_SPEC)


# -- service layer ---------------------------------------------------
def add_nib(store: Store, code: str, kind: str, width_tenths_mm: int) -> Record:
    """Register a nib with its stroke budget stated."""
    entry = store.add("calligraphy_nibs", code=code, kind=kind, width_tenths_mm=width_tenths_mm)
    entry["stroke_budget"] = STROKE_BUDGET[kind]
    return entry


def log_strokes(store: Store, nib_id: int, strokes: int) -> Record:
    """Add a session's strokes; crossing the budget retires the nib."""
    if strokes < 1:
        raise ValidationError("strokes must be positive")
    with store.transaction():
        nib = store.get_in("calligraphy_nibs", nib_id, ("in_use",), "nib")
        used = int(nib["strokes_used"]) + strokes
        entry = store.patch("calligraphy_nibs", nib_id, strokes_used=used)
        if used >= STROKE_BUDGET[str(nib["kind"])]:
            entry = store.transition("calligraphy_nibs", nib_id, "retired")
    entry["wear_bp"] = wear_bp(str(nib["kind"]), used)
    return entry


def mix_ink(
    store: Store, code: str, colour: str, pigment_grams: int, water_ml: int, mixed_at: str
) -> Record:
    """Mix a batch; strength verdict lands on the row at once."""
    parse_ts(mixed_at, "mixed_at")
    strength = ink_strength_bp(pigment_grams, water_ml)
    entry = store.add(
        "calligraphy_ink_batches",
        code=code,
        colour=colour,
        pigment_grams=pigment_grams,
        water_ml=water_ml,
        strength_bp=strength,
        mixed_at=mixed_at,
        status="usable" if strength >= USABLE_FLOOR_BP else "weak",
    )
    entry["dilution_water_ml"] = dilution_water_ml(pigment_grams, water_ml)
    return entry


def add_commission(
    store: Store, client_name: str, script: str, letters: int, sheets: int, due_at: str
) -> Record:
    """Quote a commission; the fee derives from script and paper."""
    parse_ts(due_at, "due_at")
    return store.add(
        "calligraphy_commissions",
        client_name=client_name,
        script=script,
        letters=letters,
        sheets=sheets,
        fee_cents=commission_fee_cents(script, letters, sheets),
        due_at=due_at,
    )


def deliver_commission(store: Store, commission_id: int, delivered_at: str) -> Record:
    """Deliver an accepted commission; lateness is recorded exact."""
    delivered = parse_ts(delivered_at, "delivered_at")
    with store.transaction():
        row = store.get_in("calligraphy_commissions", commission_id, ("accepted",), "commission")
        entry = store.transition(
            "calligraphy_commissions",
            commission_id,
            "delivered",
            {"delivered_at": delivered_at},
        )
    entry["days_late"] = max(0, (delivered - parse_ts(str(row["due_at"]))).days)
    return entry


def calligraphy_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Nibs, ink verdicts, and commission fees in a window."""
    window = store.window(start, end)
    return {
        "nibs_by_kind": window.groups("calligraphy_nibs", "kind", NIB_KINDS),
        "retired_nibs": store.count("calligraphy_nibs", {"status": "retired"}),
        "ink_batches": window.count("calligraphy_ink_batches", "mixed_at"),
        "weak_batches": window.count("calligraphy_ink_batches", "mixed_at", status="weak"),
        "commissions": window.count("calligraphy_commissions", "due_at"),
        "fee_cents": window.total("calligraphy_commissions", "fee_cents", "due_at"),
        "strokes_used": store.sum_field("calligraphy_nibs", "strokes_used", {}),
    }


def quote_calligraphy(
    script: str, letters: int, sheets: int, pigment_grams: int, water_ml: int
) -> Record:
    """Commission fee plus ink strength and dilution for a batch."""
    return {
        "fee_cents": commission_fee_cents(script, letters, sheets),
        "strength_bp": ink_strength_bp(pigment_grams, water_ml),
        "dilution_water_ml": dilution_water_ml(pigment_grams, water_ml),
        "usable": ink_strength_bp(pigment_grams, water_ml) >= USABLE_FLOOR_BP,
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    nib_kinds=NIB_KINDS,
    stroke_budget=STROKE_BUDGET,
    ink_colours=INK_COLOURS,
    scripts=SCRIPTS,
    cents_per_letter=CENTS_PER_LETTER,
)
list_nibs = commands.lister("calligraphy_nibs", order="code", filters=("kind", "status"))
list_inks = commands.lister("calligraphy_ink_batches", order="code", filters=("colour", "status"))
list_commissions = commands.lister("calligraphy_commissions", filters=("script", "status"))
nib_add = commands.delegate(add_nib, "code", "kind", "width_tenths_mm:int")
strokes = commands.delegate(log_strokes, "id:int", "strokes:int")
mix = commands.delegate(mix_ink, "code", "colour", "pigment_grams:int", "water_ml:int", "mixed_at")
discard = commands.transitioner("calligraphy_ink_batches", "discarded")
commission_add = commands.delegate(
    add_commission, "client_name", "script", "letters:int", "sheets:int", "due_at"
)
accept = commands.transitioner("calligraphy_commissions", "accepted")
deliver = commands.delegate(deliver_commission, "id:int", "delivered_at")
quote = commands.delegate(
    quote_calligraphy, "script", "letters:int", "sheets:int", "pigment_grams:int", "water_ml:int"
)
summary = commands.delegate(calligraphy_summary, "window")

COMMANDS = commands.registry(
    "calligraphy",
    ("catalogue", "Nib kinds, ink colours, script rates.", catalogue),
    ("quote", "Commission fee and ink strength verdict.", quote),
    ("nibs", "Calligraphy nibs (manager).", list_nibs),
    ("inks", "Ink batches (manager).", list_inks),
    ("commissions", "Commissions with client names (manager).", list_commissions),
    ("nib-add", "Register a nib (manager).", nib_add),
    ("log-strokes", "Log a session's strokes on a nib.", strokes),
    ("mix", "Mix an ink batch.", mix),
    ("discard", "Discard an ink batch (manager).", discard),
    ("commission-add", "Quote a commission (manager).", commission_add),
    ("accept", "Accept a quoted commission (manager).", accept),
    ("deliver", "Deliver an accepted commission.", deliver),
    ("summary", "Calligraphy studio summary (manager).", summary),
)
