"""Ice sculpture: carved blocks, display melt, and retirement.

Rules unique to this slice:
- A block is priced by kind and whole kilograms, and carving
  time derives from weight and the stated detail level, never
  from a guess typed at the desk.
- Melt is measured, not argued: each check weighs what is
  left, loss is stated in basis points of the block's starting
  weight, and a sculpture past the loss ceiling retires in
  the same transaction that records the weighing.
- Expected melt follows air temperature in tenths of a degree
  and exposed surface, so a warm hall shortens a display by
  arithmetic the carver can check before the doors open.
- Carver names are sensitive: block and sculpture registers
  and the summary need a manager. Starting, finishing, melt
  checks, and retirement are operator work; the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, specs_of, stamp, status, text

BLOCK_KINDS = ("clear", "blue", "snow", "firn")
DETAIL_LEVELS = ("rough", "standard", "fine")
PRICE_CENTS_PER_KG = {"clear": 140, "blue": 190, "snow": 60, "firn": 85}
DETAIL_MINUTES_PER_KG = {"rough": 2, "standard": 5, "fine": 11}
DETAIL_SURCHARGE_BP = {"rough": 0, "standard": 2_500, "fine": 7_500}
MELT_LOSS_CEILING_BP = 4_500
MELT_FLOOR_TENTHS_C = -20


def block_price_cents(kind: str, weight_kg: int) -> int:
    """Block price from kind and whole kilograms, exact cents."""
    if kind not in PRICE_CENTS_PER_KG:
        raise ValidationError(f"kind must be one of {', '.join(BLOCK_KINDS)}: {kind!r}")
    if weight_kg < 1:
        raise ValidationError("weight_kg must be positive")
    return PRICE_CENTS_PER_KG[kind] * weight_kg


def carve_minutes(weight_kg: int, detail: str) -> int:
    """Carving time from weight and detail level, whole minutes."""
    if detail not in DETAIL_MINUTES_PER_KG:
        raise ValidationError(f"detail must be one of {', '.join(DETAIL_LEVELS)}: {detail!r}")
    if weight_kg < 1:
        raise ValidationError("weight_kg must be positive")
    return weight_kg * DETAIL_MINUTES_PER_KG[detail]


def commission_cents(kind: str, weight_kg: int, detail: str) -> int:
    """Commission price: block plus the detail surcharge share."""
    base = block_price_cents(kind, weight_kg)
    if detail not in DETAIL_SURCHARGE_BP:
        raise ValidationError(f"detail must be one of {', '.join(DETAIL_LEVELS)}: {detail!r}")
    return base + base * DETAIL_SURCHARGE_BP[detail] // 10_000


def expected_melt_grams(temp_tenths_c: int, surface_dm2: int, hours: int) -> int:
    """Melt over a display stretch from temperature and surface."""
    if surface_dm2 < 0 or hours < 0:
        raise ValidationError("surface_dm2 and hours cannot be negative")
    warmth = temp_tenths_c - MELT_FLOOR_TENTHS_C
    if warmth <= 0:
        return 0
    return warmth * surface_dm2 * hours // 10


def loss_bp(start_kg: int, remaining_kg: int) -> int:
    """Share of the starting weight gone, in basis points."""
    if start_kg < 1:
        raise ValidationError("start_kg must be positive")
    if remaining_kg < 0 or remaining_kg > start_kg:
        raise ValidationError("remaining_kg must sit between zero and the start weight")
    return (start_kg - remaining_kg) * 10_000 // start_kg


BLOCK_SPEC = spec(
    "sculpture_blocks",
    code=text(max_length=20),
    kind=text(choices=BLOCK_KINDS),
    weight_kg=count(minimum=1, maximum=5_000),
    price_cents=money(),
    status=status("stored", ("stored", "carving", "displayed", "spent")),
    unique=("code",),
    transitions={
        "stored": ("carving", "spent"),
        "carving": ("displayed", "spent"),
        "displayed": ("spent",),
    },
)

SCULPTURE_SPEC = spec(
    "ice_sculptures",
    block_id=ref(),
    title=text(max_length=80),
    carver_name=text(max_length=80),
    detail=text(choices=DETAIL_LEVELS),
    started_at=stamp(),
    displayed_at=stamp(required=False),
    commission_cents=money(),
    status=status("carving", ("carving", "displayed", "retired")),
    transitions={"carving": ("displayed", "retired"), "displayed": ("retired",)},
)

MELT_SPEC = spec(
    "sculpture_melt_checks",
    sculpture_id=ref(),
    checked_at=stamp(),
    remaining_kg=count(maximum=5_000),
    loss_bp=count(maximum=10_000),
    status=status("recorded", ("recorded", "retiring")),
    transitions={"recorded": ("retiring",)},
)

SPECS = specs_of(BLOCK_SPEC, SCULPTURE_SPEC, MELT_SPEC)


# -- service layer ---------------------------------------------------
def buy_block(store: Store, code: str, kind: str, weight_kg: int) -> Record:
    """Buy a sculpture block; price derives from the catalogue."""
    return store.add(
        "sculpture_blocks",
        code=code,
        kind=kind,
        weight_kg=weight_kg,
        price_cents=block_price_cents(kind, weight_kg),
    )


def start_sculpture(
    store: Store, block_id: int, title: str, carver_name: str, detail: str, started_at: str
) -> Record:
    """Start carving a stored block; commission derives in place."""
    parse_ts(started_at, "started_at")
    with store.transaction():
        block = store.get_in("sculpture_blocks", block_id, ("stored",), "sculpture block")
        entry = store.add(
            "ice_sculptures",
            block_id=block_id,
            title=title,
            carver_name=carver_name,
            detail=detail,
            started_at=started_at,
            commission_cents=commission_cents(str(block["kind"]), int(block["weight_kg"]), detail),
        )
        store.transition("sculpture_blocks", block_id, "carving")
    entry["carve_minutes"] = carve_minutes(int(block["weight_kg"]), detail)
    return entry


def finish_sculpture(store: Store, sculpture_id: int, displayed_at: str) -> Record:
    """Put a carved sculpture on display with its block."""
    shown = parse_ts(displayed_at, "displayed_at")
    with store.transaction():
        piece = store.get_in("ice_sculptures", sculpture_id, ("carving",), "ice sculpture")
        require_order(parse_ts(str(piece["started_at"])), shown, "display")
        entry = store.transition(
            "ice_sculptures", sculpture_id, "displayed", {"displayed_at": displayed_at}
        )
        store.transition("sculpture_blocks", int(piece["block_id"]), "displayed")
    return entry


def record_melt_check(
    store: Store, sculpture_id: int, checked_at: str, remaining_kg: int
) -> Record:
    """Weigh what is left; past the loss ceiling it retires."""
    parse_ts(checked_at, "checked_at")
    with store.transaction():
        piece = store.get_in("ice_sculptures", sculpture_id, ("displayed",), "ice sculpture")
        block = store.get("sculpture_blocks", int(piece["block_id"]))
        gone = loss_bp(int(block["weight_kg"]), remaining_kg)
        retiring = gone > MELT_LOSS_CEILING_BP
        entry = store.add(
            "sculpture_melt_checks",
            sculpture_id=sculpture_id,
            checked_at=checked_at,
            remaining_kg=remaining_kg,
            loss_bp=gone,
            status="retiring" if retiring else "recorded",
        )
        if retiring:
            store.transition("ice_sculptures", sculpture_id, "retired")
            store.transition("sculpture_blocks", int(piece["block_id"]), "spent")
    entry["retired"] = retiring
    return entry


def retire_sculpture(store: Store, sculpture_id: int) -> Record:
    """Retire a sculpture early and spend its block."""
    with store.transaction():
        piece = store.get("ice_sculptures", sculpture_id)
        if piece["status"] == "retired":
            raise ConflictError(f"ice sculpture #{sculpture_id} is already retired")
        entry = store.transition("ice_sculptures", sculpture_id, "retired")
        store.transition("sculpture_blocks", int(piece["block_id"]), "spent")
    return entry


def sculpture_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Blocks, commissions, and melt verdicts over a window."""
    window = store.window(start, end)
    return {
        "blocks_by_kind": window.groups("sculpture_blocks", "kind", BLOCK_KINDS),
        "pieces_by_detail": window.groups("ice_sculptures", "detail", DETAIL_LEVELS),
        "started": window.count("ice_sculptures", "started_at"),
        "commission_cents": window.total("ice_sculptures", "commission_cents", "started_at"),
        "melt_checks": window.count("sculpture_melt_checks", "checked_at"),
        "retiring_checks": window.count("sculpture_melt_checks", "checked_at", status="retiring"),
        "block_spend_cents": store.sum_field("sculpture_blocks", "price_cents"),
    }


def quote_sculpture(kind: str, weight_kg: int, detail: str) -> Record:
    """Block price, commission, and carving time for a brief."""
    return {
        "block_price_cents": block_price_cents(kind, weight_kg),
        "commission_cents": commission_cents(kind, weight_kg, detail),
        "carve_minutes": carve_minutes(weight_kg, detail),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    block_kinds=BLOCK_KINDS,
    detail_levels=DETAIL_LEVELS,
    price_cents_per_kg=PRICE_CENTS_PER_KG,
    melt_loss_ceiling_bp=MELT_LOSS_CEILING_BP,
)
list_blocks = commands.lister("sculpture_blocks", order="code", filters=("kind", "status"))
list_pieces = commands.lister("ice_sculptures", filters=("detail", "status"))
buy = commands.delegate(buy_block, "code", "kind", "weight_kg:int")
start = commands.delegate(
    start_sculpture, "block_id:int", "title", "carver_name", "detail", "started_at"
)
finish = commands.delegate(finish_sculpture, "id:int", "displayed_at")
melt_check = commands.delegate(record_melt_check, "id:int", "checked_at", "remaining_kg:int")
retire = commands.delegate(retire_sculpture, "id:int")
quote = commands.delegate(quote_sculpture, "kind", "weight_kg:int", "detail")
summary = commands.delegate(sculpture_summary, "window")

COMMANDS = commands.registry(
    "sculptures",
    ("catalogue", "Block kinds, prices, melt ceiling.", catalogue),
    ("quote", "Price a commission brief.", quote),
    ("blocks", "Sculpture blocks (manager).", list_blocks),
    ("pieces", "Ice sculptures (manager).", list_pieces),
    ("block-add", "Buy a block (manager).", buy),
    ("start", "Start carving a stored block.", start),
    ("finish", "Put a sculpture on display.", finish),
    ("melt-check", "Weigh what melt has left.", melt_check),
    ("retire", "Retire a sculpture early.", retire),
    ("summary", "Ice sculpture summary (manager).", summary),
)
