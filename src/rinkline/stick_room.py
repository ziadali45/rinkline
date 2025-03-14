"""Team stick room: composite sticks, flex, curves, and breakage.

Rules unique to this slice:
- A stick's flex rating is the pounds of force that bend it one
  inch; the right flex is roughly half the player's weight in
  kilograms, stated here in exact grams so the check is arithmetic,
  not a shop assistant's opinion. Too stiff will not load, too
  whippy will not hold a one-timer.
- Cutting a stick stiffens it. Every 25 mm taken off the shaft
  raises the effective flex by about three points, so the room
  records the cut and computes the flex the player actually feels.
- Curves and lies are catalogue values, never free text, because
  a left-shot P92 and a right-shot P92 are different sticks and a
  picking error puts the wrong one in a player's hands.
- A stick broken inside thirty days of issue is a warranty claim
  against the supplier; broken later it is a team cost. The issue
  stamp decides, in the same transaction as the breakage record.
- The catalogue and stock list are viewer-safe. Issuing and
  recording breakage need an operator; buying stock, settling
  warranty money, and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

HANDS = ("left", "right")
CURVES = ("P92", "P88", "P28", "P90TM", "PM9", "P02")
LIES = (5, 6, 7)
BREAK_SPOTS = ("blade", "hosel", "shaft_low", "shaft_high", "butt_end")
WARRANTY_DAYS = 30
CUT_STEP_MM = 25
FLEX_PER_CUT_STEP = 3


def ideal_flex(weight_grams: int) -> int:
    """Flex near half body weight in kilograms, rounded to five."""
    if weight_grams < 25_000 or weight_grams > 160_000:
        raise ValidationError("weight_grams must sit between 25000 and 160000")
    raw = weight_grams // 2000  # half the kilograms
    return max(30, min(115, ((raw + 2) // 5) * 5))


def effective_flex(rated_flex: int, cut_mm: int) -> int:
    """Flex after cutting: three points per full 25 mm removed."""
    if rated_flex < 30 or rated_flex > 115:
        raise ValidationError("rated_flex must sit between 30 and 115")
    if cut_mm < 0 or cut_mm > 300:
        raise ValidationError("cut_mm must sit between 0 and 300")
    return rated_flex + (cut_mm // CUT_STEP_MM) * FLEX_PER_CUT_STEP


def flex_verdict(weight_grams: int, rated_flex: int, cut_mm: int) -> str:
    """Whether the cut stick loads for this player's weight."""
    gap = effective_flex(rated_flex, cut_mm) - ideal_flex(weight_grams)
    if gap < -10:
        return "too_whippy"
    if gap > 10:
        return "too_stiff"
    return "matched"


def _validate_stick(_store: Store, values: Record) -> None:
    if int(values["lie"]) not in LIES:
        raise ValidationError("lie must be 5, 6, or 7")
    if int(values["on_hand"]) > int(values["bought"]):
        raise ValidationError("on_hand cannot pass the number bought")
    effective_flex(int(values["rated_flex"]), 0)


STICK_SPEC = spec(
    "stick_stock",
    code=text(max_length=20),
    hand=text(choices=HANDS),
    curve=text(choices=CURVES),
    lie=count(minimum=5, maximum=7),
    rated_flex=count(minimum=30, maximum=115),
    length_mm=count(minimum=900, maximum=1800),
    bought=count(minimum=1, maximum=5000),
    on_hand=count(maximum=5000),
    unit_price_cents=money(),
    status=status("in_stock", ("in_stock", "depleted", "discontinued")),
    unique=("code",),
    transitions={
        "in_stock": ("depleted", "discontinued"),
        "depleted": ("in_stock", "discontinued"),
    },
    validate=_validate_stick,
)

ISSUE_SPEC = spec(
    "stick_issues",
    stock_id=ref(),
    player_name=text(max_length=80),
    weight_grams=count(minimum=25_000, maximum=160_000),
    cut_mm=count(maximum=300, default=0),
    effective_flex=count(minimum=30, maximum=160),
    issued_at=stamp(),
    status=status("in_play", ("in_play", "broken", "returned", "retired")),
    transitions={"in_play": ("broken", "returned", "retired")},
)

BREAK_SPEC = spec(
    "stick_breakages",
    issue_id=ref(),
    spot=text(choices=BREAK_SPOTS),
    broken_at=stamp(),
    warranty=count(maximum=1, default=0),
    credit_cents=money(default=0),
    status=status("recorded", ("recorded", "settled", "void")),
    transitions={"recorded": ("settled", "void")},
)

SPECS = {s.table: s for s in (STICK_SPEC, ISSUE_SPEC, BREAK_SPEC)}


# -- service layer ---------------------------------------------------
def buy_stock(
    store: Store,
    code: str,
    hand: str,
    curve: str,
    lie: int,
    rated_flex: int,
    length_mm: int,
    bought: int,
    unit_price_cents: int,
) -> Record:
    """Buy a batch of identical sticks into the room."""
    entry = store.create(
        "stick_stock",
        {
            "code": code,
            "hand": hand,
            "curve": curve,
            "lie": lie,
            "rated_flex": rated_flex,
            "length_mm": length_mm,
            "bought": bought,
            "on_hand": bought,
            "unit_price_cents": unit_price_cents,
        },
    )
    entry["batch_cost_cents"] = bought * unit_price_cents
    return entry


def issue_stick(
    store: Store,
    stock_id: int,
    player_name: str,
    weight_grams: int,
    cut_mm: int,
    issued_at: str,
) -> Record:
    """Issue one stick; a mismatched flex is refused, not noted."""
    parse_ts(issued_at, "issued_at")
    with store.transaction():
        stock = store.get_in("stick_stock", stock_id, ("in_stock",), "stick stock")
        if int(stock["on_hand"]) < 1:
            raise ConflictError(f"stick stock {stock['code']} is empty")
        verdict = flex_verdict(weight_grams, int(stock["rated_flex"]), cut_mm)
        if verdict != "matched":
            raise ConflictError(
                f"effective flex {effective_flex(int(stock['rated_flex']), cut_mm)} is "
                f"{verdict} for ideal {ideal_flex(weight_grams)}"
            )
        entry = store.create(
            "stick_issues",
            {
                "stock_id": stock_id,
                "player_name": player_name,
                "weight_grams": weight_grams,
                "cut_mm": cut_mm,
                "effective_flex": effective_flex(int(stock["rated_flex"]), cut_mm),
                "issued_at": issued_at,
            },
        )
        remaining = int(stock["on_hand"]) - 1
        store.update(
            "stick_stock",
            stock_id,
            {"on_hand": remaining, "status": "depleted" if remaining == 0 else "in_stock"},
        )
    entry["ideal_flex"] = ideal_flex(weight_grams)
    entry["on_hand_after"] = remaining
    return entry


def record_breakage(store: Store, issue_id: int, spot: str, broken_at: str) -> Record:
    """Break a stick; inside thirty days the supplier owes credit."""
    broken = parse_ts(broken_at, "broken_at")
    with store.transaction():
        issue = store.get("stick_issues", issue_id)
        if issue["status"] != "in_play":
            raise ConflictError(f"stick issue #{issue_id} is {issue['status']}")
        if broken < parse_ts(str(issue["issued_at"])):
            raise ValidationError("broken_at cannot precede issued_at")
        stock = store.get("stick_stock", int(issue["stock_id"]))
        inside = broken <= parse_ts(str(issue["issued_at"])) + timedelta(days=WARRANTY_DAYS)
        entry = store.create(
            "stick_breakages",
            {
                "issue_id": issue_id,
                "spot": spot,
                "broken_at": broken_at,
                "warranty": 1 if inside else 0,
                "credit_cents": int(stock["unit_price_cents"]) if inside else 0,
            },
        )
        store.transition("stick_issues", issue_id, "broken")
    entry["days_in_play"] = (broken - parse_ts(str(issue["issued_at"]))).days
    return entry


def settle_warranty(store: Store, breakage_id: int, settled_at: str) -> Record:
    """Settle a warranty credit; non-warranty breakage cannot settle."""
    parse_ts(settled_at, "settled_at")
    row = store.get("stick_breakages", breakage_id)
    if not int(row["warranty"]):
        raise ConflictError(f"breakage #{breakage_id} is outside the warranty window")
    return store.transition("stick_breakages", breakage_id, "settled")


def return_stick(store: Store, issue_id: int, returned_at: str) -> Record:
    """Return an unbroken stick to stock."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get("stick_issues", issue_id)
        if issue["status"] != "in_play":
            raise ConflictError(f"stick issue #{issue_id} is {issue['status']}")
        entry = store.transition("stick_issues", issue_id, "returned")
        stock = store.get("stick_stock", int(issue["stock_id"]))
        store.update(
            "stick_stock",
            int(stock["id"]),
            {"on_hand": int(stock["on_hand"]) + 1, "status": "in_stock"},
        )
    entry["on_hand_after"] = int(stock["on_hand"]) + 1
    return entry


def stick_room_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, breakage, and warranty credit over a window."""
    return {
        "issued": store.count_between("stick_issues", "issued_at", start, end),
        "broken": store.count_between("stick_breakages", "broken_at", start, end),
        "warranty_breaks": store.count_between(
            "stick_breakages", "broken_at", start, end, {"warranty": 1}
        ),
        "credit_cents": store.sum_between(
            "stick_breakages", "credit_cents", "broken_at", start, end
        ),
        "breaks_by_spot": store.group_counts(
            "stick_breakages", "spot", window=("broken_at", start, end), choices=BREAK_SPOTS
        ),
        "stock_by_curve": store.group_counts("stick_stock", "curve", choices=CURVES),
        "on_hand": store.sum_field("stick_stock", "on_hand"),
        "stock_value_cents": sum(
            int(row["on_hand"]) * int(row["unit_price_cents"])
            for row in store.list("stick_stock", where={"status": "in_stock"})
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    hands=HANDS,
    curves=CURVES,
    lies=list(LIES),
    break_spots=BREAK_SPOTS,
    warranty_days=WARRANTY_DAYS,
    cut_step_mm=CUT_STEP_MM,
    flex_per_cut_step=FLEX_PER_CUT_STEP,
)
list_stock = commands.lister("stick_stock", order="code", filters=("hand", "curve", "status"))
buy = commands.delegate(
    buy_stock,
    "code",
    "hand",
    "curve",
    "lie:int",
    "rated_flex:int",
    "length_mm:int",
    "bought:int",
    "unit_price_cents:int",
)
issue = commands.delegate(
    issue_stick, "stock_id:int", "player_name", "weight_grams:int", "cut_mm:int=0", "issued_at"
)
breakage = commands.delegate(record_breakage, "id:int", "spot", "broken_at")
settle = commands.delegate(settle_warranty, "id:int", "settled_at")
return_ = commands.delegate(return_stick, "id:int", "returned_at")
quote = commands.calculator(flex_verdict, "weight_grams:int", "rated_flex:int", "cut_mm:int=0")
summary = commands.delegate(stick_room_summary, "window")

COMMANDS = commands.registry(
    "sticks",
    ("catalogue", "Hands, curves, lies, warranty window.", catalogue),
    ("stock", "Stick stock batches.", list_stock),
    ("buy", "Buy stick stock (manager).", buy),
    ("issue", "Issue a flex-matched stick.", issue),
    ("break", "Record a broken stick.", breakage),
    ("settle", "Settle a warranty credit (manager).", settle),
    ("return", "Return an unbroken stick.", return_),
    ("flex-quote", "Is this flex matched to this weight?", quote),
    ("summary", "Stick room summary (manager).", summary),
)
