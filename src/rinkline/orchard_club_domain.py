"""Domain layer for the orchard club: plots, trees, harvests.

Split from ``orchard_club_services`` so the declarative half —
juice yields, sugar grades, pruning seasons, validators, and
specs — reads separately from the transactional services;
``orchard_club`` wires the CLI. Fruit weights are grams, sugar
basis points of Brix, juice millilitres, money integer cents.
Reports live in ``orchard_club_reports``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.orchard_club_scoring import EXPECTED_CROP_GRAMS as EXPECTED_CROP_GRAMS
from rinkline.orchard_club_scoring import GRADE_FLOORS_BP as GRADE_FLOORS_BP
from rinkline.orchard_club_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.orchard_club_scoring import JUICE_ML_PER_KG as JUICE_ML_PER_KG
from rinkline.orchard_club_scoring import MAX_DOSE_ML as MAX_DOSE_ML
from rinkline.orchard_club_scoring import PRUNING_MONTHS as PRUNING_MONTHS
from rinkline.orchard_club_scoring import ROOTSTOCKS as ROOTSTOCKS
from rinkline.orchard_club_scoring import SPRAY_KINDS as SPRAY_KINDS
from rinkline.orchard_club_scoring import TIERS as TIERS
from rinkline.orchard_club_scoring import VARIETIES as VARIETIES
from rinkline.orchard_club_scoring import WITHHOLDING_DAYS as WITHHOLDING_DAYS
from rinkline.orchard_club_scoring import dose_ok as dose_ok
from rinkline.orchard_club_scoring import expected_crop_grams as expected_crop_grams
from rinkline.orchard_club_scoring import juice_ml as juice_ml
from rinkline.orchard_club_scoring import press_fee_cents as press_fee_cents
from rinkline.orchard_club_scoring import press_minutes as press_minutes
from rinkline.orchard_club_scoring import pruning_in_season as pruning_in_season
from rinkline.orchard_club_scoring import spray_safe_at as spray_safe_at
from rinkline.orchard_club_scoring import sugar_grade as sugar_grade
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

SOILS = ("loam", "clay", "sandy", "chalk")
PLOT_STATUSES = ("planted", "fallow", "retired")
ORCHARD_MEMBER_STATUSES = ("active", "suspended", "left")
TREE_STATUSES = ("young", "bearing", "resting", "dead")
GRAFT_STATUSES = ("pending", "took", "failed")
PRESS_STATUSES = ("available", "in_use", "under_repair", "retired")
ORCHARD_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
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
