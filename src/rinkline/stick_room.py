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
from rinkline.stick_room_domain import BREAK_SPEC as BREAK_SPEC
from rinkline.stick_room_domain import BREAK_SPOTS as BREAK_SPOTS
from rinkline.stick_room_domain import CURVES as CURVES
from rinkline.stick_room_domain import CUT_STEP_MM as CUT_STEP_MM
from rinkline.stick_room_domain import FLEX_PER_CUT_STEP as FLEX_PER_CUT_STEP
from rinkline.stick_room_domain import HANDS as HANDS
from rinkline.stick_room_domain import ISSUE_SPEC as ISSUE_SPEC
from rinkline.stick_room_domain import LIES as LIES
from rinkline.stick_room_domain import SPECS as SPECS
from rinkline.stick_room_domain import STICK_SPEC as STICK_SPEC
from rinkline.stick_room_domain import WARRANTY_DAYS as WARRANTY_DAYS
from rinkline.stick_room_domain import _validate_stick as _validate_stick
from rinkline.stick_room_domain import effective_flex as effective_flex
from rinkline.stick_room_domain import flex_verdict as flex_verdict
from rinkline.stick_room_domain import ideal_flex as ideal_flex
from rinkline.store import Record, Store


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
    entry = store.add(
        "stick_stock",
        code=code,
        hand=hand,
        curve=curve,
        lie=lie,
        rated_flex=rated_flex,
        length_mm=length_mm,
        bought=bought,
        on_hand=bought,
        unit_price_cents=unit_price_cents,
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
        entry = store.add(
            "stick_issues",
            stock_id=stock_id,
            player_name=player_name,
            weight_grams=weight_grams,
            cut_mm=cut_mm,
            effective_flex=effective_flex(int(stock["rated_flex"]), cut_mm),
            issued_at=issued_at,
        )
        remaining = int(stock["on_hand"]) - 1
        store.patch(
            "stick_stock",
            stock_id,
            on_hand=remaining,
            status="depleted" if remaining == 0 else "in_stock",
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
        entry = store.add(
            "stick_breakages",
            issue_id=issue_id,
            spot=spot,
            broken_at=broken_at,
            warranty=1 if inside else 0,
            credit_cents=int(stock["unit_price_cents"]) if inside else 0,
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
        store.patch(
            "stick_stock",
            int(stock["id"]),
            on_hand=int(stock["on_hand"]) + 1,
            status="in_stock",
        )
    entry["on_hand_after"] = int(stock["on_hand"]) + 1
    return entry


def stick_room_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, breakage, and warranty credit over a window."""
    w = store.window(start, end)
    return {
        "issued": w.count("stick_issues", "issued_at"),
        "broken": w.count("stick_breakages", "broken_at"),
        "warranty_breaks": w.count("stick_breakages", "broken_at", warranty=1),
        "credit_cents": w.total("stick_breakages", "credit_cents", "broken_at"),
        "breaks_by_spot": w.groups("stick_breakages", "spot", BREAK_SPOTS, "broken_at"),
        "stock_by_curve": w.groups("stick_stock", "curve", CURVES),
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
