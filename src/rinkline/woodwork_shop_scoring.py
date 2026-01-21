"""Woodwork scoring: board feet, moisture, angles, finishes.

Species and tool kinds, transition tables, board-foot and finish
arithmetic, split from project validators and table specs.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError

BENCH_TYPES = ("joinery", "carving", "turning")
SKILLS = ("beginner", "intermediate", "advanced")
SPECIES = ("oak", "ash", "pine", "walnut", "cherry", "beech")
TOOL_KINDS = ("plane", "chisel", "saw", "router")
FINISHES = ("oil", "wax", "varnish", "shellac")
BENCH_STATUSES = ("available", "in_use", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
LOT_STATUSES = ("available", "low", "depleted", "retired")
PROJECT_STATUSES = ("planned", "milling", "joinery", "finishing", "completed", "abandoned")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
TOOL_STATUSES = ("sharp", "dull", "quarantined", "retired")
# One board foot is 144 cubic inches: 2,359,737 cubic millimetres.
MM3_PER_BOARD_FOOT = 2_359_737
# Bench hire per hour in cents by skill; advanced members need
# no supervision, beginners price in a technician's eye.
HOURLY_CENTS = {"beginner": 900, "intermediate": 600, "advanced": 450}
# Honing angle ranges in degrees by tool kind.
ANGLE_RANGES = {"plane": (25, 30), "chisel": (20, 30), "saw": (12, 20), "router": (10, 18)}
# Finish coverage in millilitres per square metre per coat, and
# drying hours before the next coat may go on.
FINISH_ML_PER_M2 = {"oil": 80, "wax": 40, "varnish": 100, "shellac": 60}
FINISH_DRYING_HOURS = {"oil": 24, "wax": 2, "varnish": 12, "shellac": 4}
# Timber is ready to work between eight and twelve percent
# moisture; wetter stock moves after the joints are cut.
MOISTURE_MIN_BP = 800
MOISTURE_MAX_BP = 1_200
WASTE_BP = 1_500
LOW_BOARDS = 5
BENCH_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
LOT_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}


def board_feet_x100(length_mm: int, width_mm: int, thickness_mm: int) -> int:
    """Timber volume in hundredths of a board foot, exact."""
    if min(length_mm, width_mm, thickness_mm) < 1:
        raise ValidationError("timber dimensions must be positive")
    return length_mm * width_mm * thickness_mm * 100 // MM3_PER_BOARD_FOOT


def boards_needed(project_mm3: int, board_mm3: int) -> int:
    """Boards to set aside for a project volume, waste included."""
    if project_mm3 < 1 or board_mm3 < 1:
        raise ValidationError("volumes must be positive")
    with_waste = project_mm3 * (10_000 + WASTE_BP) // 10_000
    return (with_waste + board_mm3 - 1) // board_mm3


def moisture_ready(moisture_bp: int) -> bool:
    """Whether timber moisture sits in the workable band."""
    return MOISTURE_MIN_BP <= moisture_bp <= MOISTURE_MAX_BP


def angle_ok(kind: str, angle_degrees: int) -> bool:
    """Whether a honing angle sits in the tool kind's range."""
    if kind not in ANGLE_RANGES:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    low, high = ANGLE_RANGES[kind]
    return low <= angle_degrees <= high


def finish_ml(finish: str, area_mm2: int, coats: int) -> int:
    """Finish volume for an area and coat count, rounded up."""
    if finish not in FINISH_ML_PER_M2:
        raise ValidationError(f"finish must be one of {', '.join(FINISHES)}: {finish!r}")
    if area_mm2 < 1 or coats < 1:
        raise ValidationError("area and coats must be positive")
    return (area_mm2 * FINISH_ML_PER_M2[finish] * coats + 999_999) // 1_000_000


def booking_fee_cents(minutes: int, skill: str) -> int:
    """Bench hire for a booking length at the skill hourly rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(SKILLS)}: {skill!r}")
    return HOURLY_CENTS[skill] * minutes // 60


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a bench booking runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "bench booking")
    return int((ends - starts).total_seconds()) // 60
