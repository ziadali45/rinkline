"""Stick room domain: constants, pure rules, validators, and specs.

Split from ``stick_room`` so the declarative half reads separately
from the service and CLI layer; ``stick_room`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, specs_of, stamp, status, text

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

SPECS = specs_of(STICK_SPEC, ISSUE_SPEC, BREAK_SPEC)
