"""Domain layer for the orchard club: plots, trees, harvests.

Split from ``orchard_club_services`` so the declarative half —
juice yields, sugar grades, pruning seasons, validators, and
specs — reads separately from the transactional services;
``orchard_club`` wires the CLI. Fruit weights are grams, sugar
basis points of Brix, juice millilitres, money integer cents.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

SOILS = ("loam", "clay", "sandy", "chalk")
TIERS = ("casual", "member", "patron")
VARIETIES = ("apple", "pear", "plum", "cherry", "quince")
ROOTSTOCKS = ("dwarf", "semi_dwarf", "vigorous")
SPRAY_KINDS = ("copper", "sulphur", "neem", "limewash")
PLOT_STATUSES = ("planted", "fallow", "retired")
ORCHARD_MEMBER_STATUSES = ("active", "suspended", "left")
TREE_STATUSES = ("young", "bearing", "resting", "dead")
GRAFT_STATUSES = ("pending", "took", "failed")
PRESS_STATUSES = ("available", "in_use", "under_repair", "retired")
ORCHARD_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
# Press hire per hour in cents by tier; patrons fund the new
# screw press and pay the least to stand at it.
HOURLY_CENTS = {"casual": 1_500, "member": 1_050, "patron": 750}
# Juice yield in millilitres per kilogram of fruit by variety;
# quinces give up their juice grudgingly, pears freely.
JUICE_ML_PER_KG = {"apple": 620, "pear": 680, "plum": 540, "cherry": 580, "quince": 420}
# Sugar grade floors in Brix basis points: dessert fruit is
# picked sweet, cider fruit is picked sharp and graded lower.
GRADE_FLOORS_BP = (("dessert", 1_400), ("cider", 1_100), ("cooking", 800))
# Expected crop in grams for a bearing tree by rootstock; a
# vigorous standard outcrops a dwarf several times over.
EXPECTED_CROP_GRAMS = {"dwarf": 18_000, "semi_dwarf": 45_000, "vigorous": 110_000}
# Pruning months by variety: stone fruit is pruned in summer
# growth to dodge silver leaf, pome fruit in winter dormancy.
PRUNING_MONTHS = {
    "apple": (11, 12, 1, 2),
    "pear": (11, 12, 1, 2),
    "plum": (6, 7, 8),
    "cherry": (6, 7, 8),
    "quince": (11, 12, 1, 2),
}
# Withholding days between spraying and picking by substance;
# copper lingers longest on the skin of the fruit.
WITHHOLDING_DAYS = {"copper": 21, "sulphur": 7, "neem": 3, "limewash": 0}
# Dose ceiling in millilitres per tree by substance.
MAX_DOSE_ML = {"copper": 250, "sulphur": 180, "neem": 120, "limewash": 900}
PLOT_TRANSITIONS = {"planted": ("fallow", "retired"), "fallow": ("planted", "retired")}
ORCHARD_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
TREE_TRANSITIONS = {
    "young": ("bearing", "dead"),
    "bearing": ("resting", "dead"),
    "resting": ("bearing", "dead"),
}
PRESS_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
ORCHARD_BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}


def juice_ml(variety: str, fruit_grams: int) -> int:
    """Juice from a pressing of fruit, exact millilitres."""
    if variety not in JUICE_ML_PER_KG:
        raise ValidationError(f"variety must be one of {', '.join(VARIETIES)}: {variety!r}")
    if fruit_grams < 1:
        raise ValidationError("fruit_grams must be positive")
    return fruit_grams * JUICE_ML_PER_KG[variety] // 1_000


def sugar_grade(brix_bp: int) -> str:
    """Grade a harvest earns at its measured sugar level."""
    if brix_bp < 0:
        raise ValidationError("brix_bp must be non-negative")
    for grade, floor in GRADE_FLOORS_BP:
        if brix_bp >= floor:
            return grade
    return "windfall"


def expected_crop_grams(rootstock: str, age_years: int) -> int:
    """Crop a tree should carry, ramping up to bearing age."""
    if rootstock not in EXPECTED_CROP_GRAMS:
        raise ValidationError(f"rootstock must be one of {', '.join(ROOTSTOCKS)}")
    if age_years < 0:
        raise ValidationError("age_years must be non-negative")
    full = EXPECTED_CROP_GRAMS[rootstock]
    if age_years < 3:
        return 0
    if age_years < 6:
        return full // 2
    return full


def pruning_in_season(variety: str, month: int) -> bool:
    """Whether a month sits in the variety's pruning window."""
    if variety not in PRUNING_MONTHS:
        raise ValidationError(f"variety must be one of {', '.join(VARIETIES)}: {variety!r}")
    if not 1 <= month <= 12:
        raise ValidationError("month must be 1-12")
    return month in PRUNING_MONTHS[variety]


def spray_safe_at(substance: str, sprayed_at: str) -> str:
    """First moment fruit may be picked after a spraying."""
    if substance not in WITHHOLDING_DAYS:
        raise ValidationError(f"substance must be one of {', '.join(SPRAY_KINDS)}")
    moment = parse_ts(sprayed_at, "sprayed_at")
    return format_ts(moment + timedelta(days=WITHHOLDING_DAYS[substance]))


def dose_ok(substance: str, dose_ml: int) -> bool:
    """Whether a spray dose sits under the substance ceiling."""
    if substance not in MAX_DOSE_ML:
        raise ValidationError(f"substance must be one of {', '.join(SPRAY_KINDS)}")
    return 0 < dose_ml <= MAX_DOSE_ML[substance]


def press_fee_cents(minutes: int, tier: str, capacity_kg: int) -> int:
    """Press hire by tier plus a per-kilogram capacity charge."""
    if minutes < 1 or capacity_kg < 1:
        raise ValidationError("minutes and capacity_kg must be positive")
    if tier not in HOURLY_CENTS:
        raise ValidationError(f"tier must be one of {', '.join(TIERS)}: {tier!r}")
    return HOURLY_CENTS[tier] * minutes // 60 + capacity_kg * 3


def press_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a press booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "press booking")
    return int((ends - starts).total_seconds()) // 60


def _check_booking(store: Store, values: Record) -> None:
    press = store.get("orchard_presses", int(values["press_id"]))
    member = store.get("orchard_members", int(values["member_id"]))
    minutes = press_minutes(str(values["starts_at"]), str(values["ends_at"]))
    fee = press_fee_cents(minutes, str(member["tier"]), int(press["capacity_kg"]))
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if press["status"] in ("under_repair", "retired"):
        raise ConflictError(f"press is {press['status']}")
    if member["status"] != "active":
        raise ConflictError(f"presser {member['name']} is {member['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("press_id", "press"), ("member_id", "member")):
        clash = store.overlapping(
            "orchard_press_bookings", starts, ends, where={field: int(values[field])}
        )
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_pruning(store: Store, values: Record) -> None:
    tree = store.get("orchard_trees", int(values["tree_id"]))
    month = parse_ts(str(values["pruned_at"]), "pruned_at").month
    in_season = pruning_in_season(str(tree["variety"]), month)
    require_computed(values, "in_season", 1 if in_season else 0)
    if creating(values) and tree["status"] == "dead":
        raise ConflictError("tree is dead")


def _check_harvest(store: Store, values: Record) -> None:
    tree = store.get("orchard_trees", int(values["tree_id"]))
    if creating(values) and tree["status"] != "bearing":
        raise ConflictError(f"tree is {tree['status']}, not bearing")
    latest_spray = store.latest(
        "orchard_sprays", where={"tree_id": int(values["tree_id"])}, order="sprayed_at"
    )
    if creating(values) and latest_spray is not None:
        safe = spray_safe_at(str(latest_spray["substance"]), str(latest_spray["sprayed_at"]))
        if parse_ts(str(values["harvested_at"])) < parse_ts(safe):
            raise ConflictError(f"fruit is inside its withholding period until {safe}")


def _check_pressing(store: Store, values: Record) -> None:
    store.get("orchard_presses", int(values["press_id"]))
    store.get("orchard_members", int(values["member_id"]))
    ml = juice_ml(str(values["variety"]), int(values["fruit_grams"]))
    require_computed(values, "juice_ml", ml)


def _check_spray(store: Store, values: Record) -> None:
    tree = store.get("orchard_trees", int(values["tree_id"]))
    require_computed(
        values, "passed", 1 if dose_ok(str(values["substance"]), int(values["dose_ml"])) else 0
    )
    if creating(values) and tree["status"] == "dead":
        raise ConflictError("tree is dead")


PLOT_SPEC = spec(
    "orchard_plots",
    code=text(max_length=20),
    name=text(max_length=60),
    soil=text(choices=SOILS),
    area_m2=count(minimum=10, maximum=1_000_000),
    status=status("planted", PLOT_STATUSES),
    unique=("code",),
    transitions=PLOT_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "orchard_members",
    name=text(),
    joined_at=stamp(),
    email=email("email"),
    tier=text(choices=TIERS),
    status=status("active", ORCHARD_MEMBER_STATUSES),
    unique=("email",),
    transitions=ORCHARD_MEMBER_TRANSITIONS,
)
TREE_SPEC = spec(
    "orchard_trees",
    plot_id=ref(),
    label=text(max_length=40),
    variety=text(choices=VARIETIES),
    rootstock=text(choices=ROOTSTOCKS),
    planted_at=stamp(),
    status=status("young", TREE_STATUSES),
    transitions=TREE_TRANSITIONS,
)
PRUNING_SPEC = recorded_spec(
    "orchard_prunings",
    tree_id=ref(),
    pruned_at=stamp(),
    pruner_name=text(),
    cuts=count(minimum=1, maximum=2_000),
    wood_grams=count(minimum=0, maximum=500_000),
    in_season=count(minimum=0, maximum=1),
    validate=_check_pruning,
)
GRAFT_SPEC = spec(
    "orchard_grafts",
    tree_id=ref(),
    scion_variety=text(choices=VARIETIES),
    grafted_at=stamp(),
    grafter_name=text(),
    status=status("pending", GRAFT_STATUSES),
    transitions={"pending": ("took", "failed")},
)
HARVEST_SPEC = recorded_spec(
    "orchard_harvests",
    tree_id=ref(),
    harvested_at=stamp(),
    picker_name=text(),
    fruit_grams=count(minimum=1, maximum=5_000_000),
    brix_bp=count(minimum=0, maximum=3_000),
    validate=_check_harvest,
)
PRESS_SPEC = spec(
    "orchard_presses",
    code=text(max_length=20),
    name=text(max_length=60),
    capacity_kg=count(minimum=5, maximum=1_000),
    status=status("available", PRESS_STATUSES),
    unique=("code",),
    transitions=PRESS_TRANSITIONS,
)
BOOKING_SPEC = spec(
    "orchard_press_bookings",
    press_id=ref(),
    fee_cents=money(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("booked", ORCHARD_BOOKING_STATUSES),
    transitions=ORCHARD_BOOKING_TRANSITIONS,
    validate=_check_booking,
)
PRESSING_SPEC = recorded_spec(
    "orchard_pressings",
    press_id=ref(),
    member_id=ref(),
    variety=text(choices=VARIETIES),
    fruit_grams=count(minimum=1, maximum=5_000_000),
    pressed_at=stamp(),
    juice_ml=count(minimum=0, maximum=5_000_000),
    validate=_check_pressing,
)
SPRAY_SPEC = recorded_spec(
    "orchard_sprays",
    tree_id=ref(),
    substance=text(choices=SPRAY_KINDS),
    dose_ml=count(minimum=1, maximum=5_000),
    sprayed_at=stamp(),
    sprayer_name=text(),
    passed=count(minimum=0, maximum=1),
    validate=_check_spray,
)

# Canker ceiling in basis points of bark circumference; past
# it the tree rests a season while the lesion is cut out.
CANKER_MAX_BP = 500


def canker_ok(canker_bp: int) -> bool:
    """Whether canker spread sits under the resting ceiling."""
    return 0 <= canker_bp <= CANKER_MAX_BP


def _check_inspection(store: Store, values: Record) -> None:
    tree = store.get("orchard_trees", int(values["tree_id"]))
    require_computed(values, "passed", 1 if canker_ok(int(values["canker_bp"])) else 0)
    if creating(values) and tree["status"] == "dead":
        raise ConflictError("tree is dead")


INSPECTION_SPEC = recorded_spec(
    "orchard_inspections",
    tree_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    canker_bp=count(minimum=0, maximum=10_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)

SPECS = specs_of(
    PLOT_SPEC,
    MEMBER_SPEC,
    TREE_SPEC,
    PRUNING_SPEC,
    GRAFT_SPEC,
    HARVEST_SPEC,
    PRESS_SPEC,
    BOOKING_SPEC,
    PRESSING_SPEC,
    SPRAY_SPEC,
    INSPECTION_SPEC,
)
