"""Domain layer for the textile studio: looms, yarn, dye, bookings.

Split from ``textile_studio_services`` so the declarative half
reads separately from the transactional service functions;
``textile_studio`` wires the CLI. Yarn and dye are whole grams,
sett ends per centimetre, ratios and tension basis points, and
money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

LOOM_KINDS = ("floor", "table", "rigid_heddle", "tapestry", "inkle")
FIBRES = ("wool", "cotton", "linen", "silk", "alpaca", "bamboo")
MEMBER_TIERS = ("member", "student", "resident")
# Loom hire per hour in cents by tier; residents weave at the
# studio daily and pay the lowest rate, students half of member.
HOURLY_RATE_CENTS = {"member": 600, "student": 300, "resident": 200}
LOOM_STATUSES = ("available", "in_use", "under_repair", "retired")
YARN_STATUSES = ("available", "low", "depleted", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PROJECT_STATUSES = ("warped", "weaving", "finishing", "completed", "abandoned")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
# Dye uptake the studio accepts, basis points of yarn weight:
# under one percent barely tints, over eight wastes dyestuff.
DYE_MIN_BP = 100
DYE_MAX_BP = 800
TENSION_PASS_BP = 7_000
LOW_YARN_GRAMS = 100


def warp_ends(width_cm: int, sett_per_cm: int) -> int:
    """Warp threads a cloth width needs at a stated sett."""
    if width_cm < 1 or sett_per_cm < 1:
        raise ValidationError("width_cm and sett_per_cm must be positive")
    return width_cm * sett_per_cm


def yarn_needed_grams(warp_cm: int, weft_cm: int, sett_per_cm: int, grams_per_metre: int) -> int:
    """Yarn a woven piece takes, warp and weft, whole grams.

    Warp threads run the warp length at the sett across the
    width; weft picks run the width at the same sett along the
    length. Both are carried in centimetres and the yarn's
    grams per metre, with a tenth added for loom waste.
    """
    if warp_cm < 1 or weft_cm < 1 or sett_per_cm < 1 or grams_per_metre < 1:
        raise ValidationError("dimensions, sett, and grams_per_metre must be positive")
    width_cm = weft_cm
    warp_metres = warp_ends(width_cm, sett_per_cm) * warp_cm // 100
    weft_metres = sett_per_cm * warp_cm * width_cm // 100
    total_metres = warp_metres + weft_metres
    return total_metres * grams_per_metre * 11 // 10


def dye_ratio_bp(dye_grams: int, yarn_grams: int) -> int:
    """Dyestuff as basis points of the yarn weight dyed."""
    return basis_points(dye_grams, yarn_grams, "yarn grams")


def dye_within_range(dye_grams: int, yarn_grams: int) -> bool:
    """Whether a dye bath sits inside the studio's uptake range."""
    ratio = dye_ratio_bp(dye_grams, yarn_grams)
    return DYE_MIN_BP <= ratio <= DYE_MAX_BP


def shrinkage_bp(before_cm: int, after_cm: int) -> int:
    """Cloth shrinkage on washing, basis points of the loom state."""
    if before_cm < 1 or after_cm < 0 or after_cm > before_cm:
        raise ValidationError("after_cm sits between zero and before_cm")
    return (before_cm - after_cm) * 10_000 // before_cm


def booking_fee_cents(minutes: int, tier: str) -> int:
    """Loom hire fee for a booking length at the tier hourly rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if tier not in HOURLY_RATE_CENTS:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return HOURLY_RATE_CENTS[tier] * minutes // 60


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a loom booking runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "loom booking")
    return int((ends - starts).total_seconds()) // 60


def yarn_cost_cents(grams: int, price_cents_per_100g: int) -> int:
    """Cost of a yarn quantity at its lot price per hundred grams."""
    if grams < 0 or price_cents_per_100g < 0:
        raise ValidationError("grams and price must not be negative")
    return grams * price_cents_per_100g // 100


def tension_passes(tension_bp: int) -> bool:
    """Whether a loom's warp tension passes the studio check."""
    if not 0 <= tension_bp <= 10_000:
        raise ValidationError("tension_bp must sit 0-10000")
    return tension_bp >= TENSION_PASS_BP


def _check_project(store: Store, values: Record) -> None:
    loom = store.get("textile_looms", int(values["loom_id"]))
    member = store.get("textile_members", int(values["member_id"]))
    if creating(values) and loom["status"] not in ("available", "in_use"):
        raise ConflictError(f"loom is {loom['status']}")
    if creating(values) and member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    if int(values["width_cm"]) > int(loom["width_cm"]):
        raise ValidationError("cloth width exceeds the loom's weaving width")


def _check_booking(store: Store, values: Record) -> None:
    loom = store.get("textile_looms", int(values["loom_id"]))
    member = store.get("textile_members", int(values["member_id"]))
    minutes = booking_minutes(str(values["starts_at"]), str(values["ends_at"]))
    expected = booking_fee_cents(minutes, str(member["tier"]))
    require_computed(values, "fee_cents", expected)
    if not creating(values):
        return
    if loom["status"] in ("under_repair", "retired"):
        raise ConflictError(f"loom is {loom['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    clash = store.overlapping(
        "textile_bookings",
        parse_ts(str(values["starts_at"])),
        parse_ts(str(values["ends_at"])),
        where={"loom_id": loom["id"]},
    )
    if clash is not None:
        raise ConflictError(f"loom already booked in booking #{clash['id']} then")
    member_clash = store.overlapping(
        "textile_bookings",
        parse_ts(str(values["starts_at"])),
        parse_ts(str(values["ends_at"])),
        where={"member_id": member["id"]},
    )
    if member_clash is not None:
        raise ConflictError(f"member already weaves in booking #{member_clash['id']} then")


def _check_dye(store: Store, values: Record) -> None:
    lot = store.get("textile_yarn_lots", int(values["yarn_lot_id"]))
    if creating(values) and lot["status"] in ("depleted", "retired"):
        raise ConflictError(f"yarn lot is {lot['status']}")
    if int(values["grams"]) > int(lot["grams_left"]):
        raise ConflictError(f"yarn lot holds {lot['grams_left']} g, not {values['grams']} g")
    ratio = dye_ratio_bp(int(values["dye_grams"]), int(values["grams"]))
    require_computed(values, "dye_bp", ratio)
    if not DYE_MIN_BP <= ratio <= DYE_MAX_BP:
        raise ValidationError(f"dye ratio {ratio} bp sits outside the studio range")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("textile_looms", int(values["loom_id"]))
    expected = 1 if tension_passes(int(values["tension_bp"])) else 0
    require_computed(values, "passed", expected)


def _check_yarn_use(store: Store, values: Record) -> None:
    lot = store.get("textile_yarn_lots", int(values["yarn_lot_id"]))
    project = store.get("textile_projects", int(values["project_id"]))
    if creating(values) and project["status"] in ("completed", "abandoned"):
        raise ConflictError(f"project is {project['status']}")
    if int(values["grams"]) > int(lot["grams_left"]):
        raise ConflictError(f"yarn lot holds {lot['grams_left']} g, not {values['grams']} g")
    expected = yarn_cost_cents(int(values["grams"]), int(lot["price_cents_per_100g"]))
    require_computed(values, "cost_cents", expected)


LOOM_SPEC = spec(
    "textile_looms",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=LOOM_KINDS),
    width_cm=count(minimum=10, maximum=300),
    shafts=count(minimum=0, maximum=32),
    status=status("available", LOOM_STATUSES),
    unique=("code",),
    transitions={
        "available": ("in_use", "under_repair", "retired"),
        "in_use": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
)

YARN_SPEC = spec(
    "textile_yarn_lots",
    code=text(max_length=20),
    fibre=text(choices=FIBRES),
    colour=text(max_length=40),
    grams_total=count(minimum=1, maximum=1_000_000),
    grams_left=count(minimum=0, maximum=1_000_000),
    price_cents_per_100g=money(),
    status=status("available", YARN_STATUSES),
    unique=("code",),
    transitions={
        "available": ("low", "depleted", "retired"),
        "low": ("available", "depleted", "retired"),
        "depleted": ("available", "retired"),
    },
)

MEMBER_SPEC = spec(
    "textile_members",
    name=text(),
    tier=text(choices=MEMBER_TIERS),
    email=email("email"),
    joined_at=stamp(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions={
        "active": ("suspended", "left"),
        "suspended": ("active", "left"),
    },
)

PROJECT_SPEC = spec(
    "textile_projects",
    member_id=ref(),
    loom_id=ref(),
    title=text(max_length=80),
    width_cm=count(minimum=1, maximum=300),
    warp_cm=count(minimum=1, maximum=5_000),
    sett_per_cm=count(minimum=1, maximum=40),
    status=status("warped", PROJECT_STATUSES),
    transitions={
        "warped": ("weaving", "abandoned"),
        "weaving": ("finishing", "abandoned"),
        "finishing": ("completed",),
    },
    validate=_check_project,
)

BOOKING_SPEC = spec(
    "textile_bookings",
    loom_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    status=status("booked", BOOKING_STATUSES),
    transitions={
        "checked_in": ("completed",),
        "booked": ("checked_in", "cancelled", "no_show"),
    },
    validate=_check_booking,
)

DYE_SPEC = recorded_spec(
    "textile_dye_batches",
    yarn_lot_id=ref(),
    dyed_at=stamp(),
    dyer_name=text(),
    grams=count(minimum=1, maximum=1_000_000),
    dye_grams=count(minimum=1, maximum=100_000),
    dye_bp=count(minimum=0, maximum=10_000),
    shade=text(max_length=40),
    validate=_check_dye,
)

INSPECTION_SPEC = recorded_spec(
    "textile_inspections",
    loom_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    tension_bp=count(minimum=0, maximum=10_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)

YARN_USE_SPEC = recorded_spec(
    "textile_yarn_uses",
    yarn_lot_id=ref(),
    project_id=ref(),
    used_at=stamp(),
    grams=count(minimum=1, maximum=1_000_000),
    cost_cents=money(),
    validate=_check_yarn_use,
)

SPECS = specs_of(
    LOOM_SPEC,
    YARN_SPEC,
    MEMBER_SPEC,
    PROJECT_SPEC,
    BOOKING_SPEC,
    DYE_SPEC,
    INSPECTION_SPEC,
    YARN_USE_SPEC,
)
