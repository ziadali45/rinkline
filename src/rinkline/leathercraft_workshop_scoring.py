"""Scoring for the leathercraft workshop: exact arithmetic.

Hide yield, stitch counts, thread length, dye volume, bench
fees, and bevel windows, with the catalogue constants they
price from, split from ``leathercraft_workshop_domain`` so
pure arithmetic reads apart from validators and specs."""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError

BENCH_KINDS = ("cutting", "stitching", "tooling")
LEATHER_BENCH_STATUSES = ("available", "in_use", "under_repair", "retired")
LEATHER_MEMBER_STATUSES = ("active", "suspended", "left")
LEATHER_HIDE_STATUSES = ("available", "low", "depleted", "retired")
PROJECT_STATUSES = ("planned", "cutting", "stitching", "edging", "finished", "scrapped")
LEATHER_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
LEATHER_TOOL_STATUSES = ("sharp", "dull", "damaged", "retired")
LEATHER_LOW_DM2 = 20
LEATHER_BENCH_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
LEATHER_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
LEATHER_HIDE_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}
LEATHER_BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}
LEATHER_TOOL_TRANSITIONS = {
    "sharp": ("dull", "damaged", "retired"),
    "dull": ("sharp", "damaged"),
    "damaged": ("sharp", "retired"),
}


LEATHER_SKILLS = ("beginner", "intermediate", "advanced")


HIDE_SPECIES = ("cow", "goat", "pig", "sheep")


ITEM_KINDS = ("wallet", "belt", "bag", "gloves", "sheath")


TOOL_KINDS = ("awl", "knife", "beveler", "pricking_iron", "skiver")


DYE_COLOURS = ("tan", "chestnut", "black", "oxblood", "natural")


# Bench time per hour in cents by skill; a beginner prices in
# the saddler checking every cut line before the knife falls.
HOURLY_CENTS = {"beginner": 1_200, "intermediate": 900, "advanced": 750}


# Cutting waste in basis points by species: goat hides are
# small and scarred at the edges, cow sides cut clean.
WASTE_BP = {"cow": 800, "goat": 1_800, "pig": 1_200, "sheep": 1_500}


# Saddle-stitch density window in stitches per centimetre,
# tenths, by item; gloves need fine stitches, sheaths coarse.
STITCH_WINDOW_X10 = {
    "wallet": (50, 70),
    "belt": (40, 60),
    "bag": (35, 55),
    "gloves": (60, 85),
    "sheath": (30, 45),
}


# Thread length factor in basis points of seam length: two
# needles crossing in every hole eat roughly four seam lengths.
THREAD_FACTOR_BP = 42_000


# Dye coverage in millilitres per square decimetre per coat.
DYE_ML_PER_DM2 = {"tan": 6, "chestnut": 7, "black": 8, "oxblood": 7, "natural": 4}


# Edge bevel angle window in degrees by tool kind; a skiver
# ground steep digs, ground shallow it skates.
ANGLE_WINDOW = {
    "awl": (15, 25),
    "knife": (20, 30),
    "beveler": (30, 45),
    "pricking_iron": (10, 20),
    "skiver": (12, 22),
}


def usable_dm2(species: str, area_dm2: int) -> int:
    """Cuttable area of a hide after species waste, exact."""
    if species not in WASTE_BP:
        raise ValidationError(f"species must be one of {', '.join(HIDE_SPECIES)}: {species!r}")
    if area_dm2 < 1:
        raise ValidationError("area_dm2 must be positive")
    return area_dm2 * (10_000 - WASTE_BP[species]) // 10_000


def hides_needed(species: str, hide_dm2: int, project_dm2: int) -> int:
    """Whole hides to set aside for a project area."""
    if project_dm2 < 1:
        raise ValidationError("project_dm2 must be positive")
    usable = usable_dm2(species, hide_dm2)
    if usable < 1:
        raise ValidationError("hide yields no usable area")
    return (project_dm2 + usable - 1) // usable


def stitch_count(seam_cm: int, stitches_per_cm_x10: int) -> int:
    """Stitches along a seam at a stated density, rounded up."""
    if seam_cm < 1 or stitches_per_cm_x10 < 1:
        raise ValidationError("seam and stitch density must be positive")
    return (seam_cm * stitches_per_cm_x10 + 9) // 10


def thread_mm(seam_cm: int) -> int:
    """Saddle-stitch thread for a seam, both needles counted."""
    if seam_cm < 1:
        raise ValidationError("seam_cm must be positive")
    return seam_cm * 10 * THREAD_FACTOR_BP // 10_000


def stitch_passed(item: str, stitches_per_cm_x10: int) -> bool:
    """Whether stitch density sits in the item's window."""
    if item not in STITCH_WINDOW_X10:
        raise ValidationError(f"item must be one of {', '.join(ITEM_KINDS)}: {item!r}")
    low, high = STITCH_WINDOW_X10[item]
    return low <= stitches_per_cm_x10 <= high


def dye_ml(colour: str, area_dm2: int, coats: int) -> int:
    """Dye volume for an area and coat count, exact."""
    if colour not in DYE_ML_PER_DM2:
        raise ValidationError(f"colour must be one of {', '.join(DYE_COLOURS)}: {colour!r}")
    if area_dm2 < 1 or coats < 1:
        raise ValidationError("area and coats must be positive")
    return DYE_ML_PER_DM2[colour] * area_dm2 * coats


def bench_fee_cents(minutes: int, skill: str) -> int:
    """Bench hire for a booking length at the skill rate."""
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(LEATHER_SKILLS)}: {skill!r}")
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    return HOURLY_CENTS[skill] * minutes // 60


def bench_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a bench booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "bench booking")
    return int((ends - starts).total_seconds()) // 60


def angle_sound(kind: str, angle_degrees: int) -> bool:
    """Whether a strop angle sits in the tool kind's window."""
    if kind not in ANGLE_WINDOW:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    low, high = ANGLE_WINDOW[kind]
    return low <= angle_degrees <= high
