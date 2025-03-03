"""Rental helmets: head sizing, shell life, and liner hygiene.

Rules unique to this slice:
- Helmets are sized by head circumference in exact millimetres.
  A shell more than 20 mm larger than the head rotates on impact,
  so the hire check refuses a loose fit instead of handing over
  whatever is nearest the desk.
- The expanded-polystyrene liner crushes once and does not
  recover. A helmet that took a recorded impact is retired in
  the same transaction, even if the shell looks untouched.
- Shells age out six years after manufacture whether hired or
  not; ultraviolet and sweat do the work quietly. The expiry is
  derived from the manufacture stamp, never retyped.
- Liners are washed after every hire and the wash is counted.
  A helmet whose liner has survived forty washes gets a new
  liner before its next hire, because padding compresses flat.
- Sizes and the fleet list are viewer-safe. Hires, returns, and
  washes need an operator; buying, retiring, and the summary
  (which names hirers) need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

SHELL_SIZES = ("xs", "s", "m", "l", "xl")
# Largest head circumference each shell fits, millimetres.
SHELL_MAX_MM = {"xs": 520, "s": 550, "m": 580, "l": 610, "xl": 640}
MAX_SLACK_MM = 20
SHELL_LIFE_YEARS = 6
LINER_WASH_LIMIT = 40
HIRE_FEE_CENTS = 500
LOSS_FEE_CENTS = 4500


def shell_for(head_mm: int) -> str:
    """Smallest shell that fits this head circumference."""
    if head_mm < 440 or head_mm > 640:
        raise ValidationError("head_mm must sit between 440 and 640")
    for size in SHELL_SIZES:
        if head_mm <= SHELL_MAX_MM[size]:
            return size
    raise ValidationError("head_mm exceeds the largest shell")  # pragma: no cover


def fit_slack_mm(head_mm: int, shell_size: str) -> int:
    """Millimetres of slack between head and shell ceiling."""
    if shell_size not in SHELL_MAX_MM:
        raise ValidationError(f"shell_size must be one of {', '.join(SHELL_SIZES)}")
    return SHELL_MAX_MM[shell_size] - head_mm


def fit_ok(head_mm: int, shell_size: str) -> bool:
    """True when the shell fits without rotating slack."""
    slack = fit_slack_mm(head_mm, shell_size)
    return 0 <= slack <= MAX_SLACK_MM


def shell_expires_at(manufactured_at: str) -> str:
    """Shell retirement date, six years after manufacture."""
    made = parse_ts(manufactured_at, "manufactured_at")
    try:
        expiry = made.replace(year=made.year + SHELL_LIFE_YEARS)
    except ValueError:
        expiry = made.replace(year=made.year + SHELL_LIFE_YEARS, day=28)
    return format_ts(expiry)


HELMET_SPEC = spec(
    "hire_helmets",
    code=text(max_length=20),
    shell_size=text(choices=SHELL_SIZES),
    manufactured_at=stamp(),
    liner_washes=count(maximum=10_000, default=0),
    hires=count(maximum=100_000, default=0),
    status=status("available", ("available", "on_hire", "washing", "retired")),
    unique=("code",),
    transitions={
        "available": ("on_hire", "washing", "retired"),
        "on_hire": ("washing", "retired"),
        "washing": ("available", "retired"),
    },
)

HIRE_SPEC = spec(
    "helmet_hires",
    helmet_id=ref(),
    hirer_name=text(max_length=80),
    head_mm=count(minimum=440, maximum=640),
    hired_at=stamp(),
    returned_at=stamp(required=False),
    fee_cents=money(default=HIRE_FEE_CENTS),
    impact=count(maximum=1, default=0),
    status=status("out", ("out", "returned", "lost")),
    transitions={"out": ("returned", "lost")},
)

WASH_SPEC = spec(
    "helmet_liner_washes",
    helmet_id=ref(),
    washed_at=stamp(),
    liner_replaced=count(maximum=1, default=0),
    washer_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (HELMET_SPEC, HIRE_SPEC, WASH_SPEC)}


# -- service layer ---------------------------------------------------
def add_helmet(store: Store, code: str, shell_size: str, manufactured_at: str) -> Record:
    """Add a helmet; its retirement date derives from manufacture."""
    parse_ts(manufactured_at, "manufactured_at")
    entry = store.create(
        "hire_helmets",
        {"code": code, "shell_size": shell_size, "manufactured_at": manufactured_at},
    )
    entry["shell_expires_at"] = shell_expires_at(manufactured_at)
    entry["fits_up_to_mm"] = SHELL_MAX_MM[shell_size]
    return entry


def hire_helmet(
    store: Store, helmet_id: int, hirer_name: str, head_mm: int, hired_at: str
) -> Record:
    """Hire a helmet after fit, shell-life, and liner checks."""
    hired = parse_ts(hired_at, "hired_at")
    with store.transaction():
        helmet = store.get_in("hire_helmets", helmet_id, ("available",), "helmet")
        if not fit_ok(head_mm, str(helmet["shell_size"])):
            slack = fit_slack_mm(head_mm, str(helmet["shell_size"]))
            raise ConflictError(f"shell {helmet['shell_size']} leaves {slack} mm slack")
        if hired >= parse_ts(shell_expires_at(str(helmet["manufactured_at"]))):
            raise ConflictError(f"helmet {helmet['code']} shell has aged out")
        if int(helmet["liner_washes"]) >= LINER_WASH_LIMIT:
            raise ConflictError(f"helmet {helmet['code']} liner is due replacement")
        entry = store.create(
            "helmet_hires",
            {
                "helmet_id": helmet_id,
                "hirer_name": hirer_name,
                "head_mm": head_mm,
                "hired_at": hired_at,
                "fee_cents": HIRE_FEE_CENTS,
            },
        )
        store.update(
            "hire_helmets",
            helmet_id,
            {"status": "on_hire", "hires": int(helmet["hires"]) + 1},
        )
    entry["recommended_shell"] = shell_for(head_mm)
    return entry


def return_helmet(store: Store, hire_id: int, returned_at: str, impact: bool) -> Record:
    """Return a helmet; a recorded impact retires it at once."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        hire = store.get("helmet_hires", hire_id)
        if hire["status"] != "out":
            raise ConflictError(f"hire #{hire_id} is {hire['status']}")
        entry = store.transition(
            "helmet_hires",
            hire_id,
            "returned",
            {"returned_at": returned_at, "impact": 1 if impact else 0},
        )
        store.update(
            "hire_helmets",
            int(hire["helmet_id"]),
            {"status": "retired" if impact else "washing"},
        )
    entry["helmet_status"] = "retired" if impact else "washing"
    return entry


def wash_liner(
    store: Store, helmet_id: int, washed_at: str, liner_replaced: bool, washer_name: str
) -> Record:
    """Wash a liner; replacing it resets the wash counter."""
    parse_ts(washed_at, "washed_at")
    with store.transaction():
        helmet = store.get("hire_helmets", helmet_id)
        if helmet["status"] not in ("washing", "available"):
            raise ConflictError(f"helmet {helmet['code']} is {helmet['status']}")
        entry = store.create(
            "helmet_liner_washes",
            {
                "helmet_id": helmet_id,
                "washed_at": washed_at,
                "liner_replaced": 1 if liner_replaced else 0,
                "washer_name": washer_name,
            },
        )
        washes = 0 if liner_replaced else int(helmet["liner_washes"]) + 1
        store.update("hire_helmets", helmet_id, {"status": "available", "liner_washes": washes})
    entry["liner_washes_after"] = washes
    entry["liner_due"] = washes >= LINER_WASH_LIMIT
    return entry


def mark_lost(store: Store, hire_id: int, at: str) -> Record:
    """Write off a lost helmet at the exact loss fee."""
    parse_ts(at, "at")
    with store.transaction():
        hire = store.get("helmet_hires", hire_id)
        if hire["status"] != "out":
            raise ConflictError(f"hire #{hire_id} is {hire['status']}")
        entry = store.transition(
            "helmet_hires", hire_id, "lost", {"returned_at": at, "fee_cents": LOSS_FEE_CENTS}
        )
        store.update("hire_helmets", int(hire["helmet_id"]), {"status": "retired"})
    entry["loss_fee_cents"] = LOSS_FEE_CENTS
    return entry


def helmet_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hires, fees, impacts, and washes over a window."""
    return {
        "hires": store.count_between("helmet_hires", "hired_at", start, end),
        "fees_cents": store.sum_between("helmet_hires", "fee_cents", "hired_at", start, end),
        "impacts": store.count_between("helmet_hires", "hired_at", start, end, {"impact": 1}),
        "lost": store.count_between("helmet_hires", "hired_at", start, end, {"status": "lost"}),
        "washes": store.count_between("helmet_liner_washes", "washed_at", start, end),
        "liners_replaced": store.count_between(
            "helmet_liner_washes", "washed_at", start, end, {"liner_replaced": 1}
        ),
        "fleet_by_size": store.group_counts("hire_helmets", "shell_size", choices=SHELL_SIZES),
        "fleet_by_status": store.group_counts(
            "hire_helmets", "status", choices=("available", "on_hire", "washing", "retired")
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    shell_sizes=SHELL_SIZES,
    shell_max_mm=SHELL_MAX_MM,
    max_slack_mm=MAX_SLACK_MM,
    shell_life_years=SHELL_LIFE_YEARS,
    liner_wash_limit=LINER_WASH_LIMIT,
    hire_fee_cents=HIRE_FEE_CENTS,
    loss_fee_cents=LOSS_FEE_CENTS,
)
list_helmets = commands.lister("hire_helmets", order="code", filters=("shell_size", "status"))
add = commands.delegate(add_helmet, "code", "shell_size", "manufactured_at")
hire = commands.delegate(hire_helmet, "helmet_id:int", "hirer_name", "head_mm:int", "hired_at")
return_ = commands.delegate(return_helmet, "id:int", "returned_at", "impact:flag")
wash = commands.delegate(
    wash_liner, "helmet_id:int", "washed_at", "liner_replaced:flag", "washer_name"
)
lost = commands.delegate(mark_lost, "id:int", "at")
size_quote = commands.calculator(shell_for, "head_mm:int")
summary = commands.delegate(helmet_summary, "window")

COMMANDS = commands.registry(
    "helmets",
    ("catalogue", "Shell sizes, life, liner limit, fees.", catalogue),
    ("fleet", "Rental helmet fleet.", list_helmets),
    ("add", "Add a helmet (manager).", add),
    ("hire", "Hire a fitted helmet.", hire),
    ("return", "Return a helmet; impact retires it.", return_),
    ("wash", "Wash or replace a liner.", wash),
    ("lost", "Write off a lost helmet.", lost),
    ("size-quote", "Smallest shell for this head.", size_quote),
    ("summary", "Helmet hire summary (manager).", summary),
)
