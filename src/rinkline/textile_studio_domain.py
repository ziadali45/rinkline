"""Domain layer for the textile studio: looms, yarn, dye, bookings.

Split from ``textile_studio_services`` so the declarative half
reads separately from the transactional service functions;
``textile_studio`` wires the CLI. Yarn and dye are whole grams,
sett ends per centimetre, ratios and tension basis points, and
money integer cents.
Scoring constants and arithmetic live in ``textile_studio_scoring``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.textile_studio_scoring import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.textile_studio_scoring import DYE_MAX_BP as DYE_MAX_BP
from rinkline.textile_studio_scoring import DYE_MIN_BP as DYE_MIN_BP
from rinkline.textile_studio_scoring import FIBRES as FIBRES
from rinkline.textile_studio_scoring import HOURLY_RATE_CENTS as HOURLY_RATE_CENTS
from rinkline.textile_studio_scoring import LOOM_KINDS as LOOM_KINDS
from rinkline.textile_studio_scoring import LOOM_STATUSES as LOOM_STATUSES
from rinkline.textile_studio_scoring import LOW_YARN_GRAMS as LOW_YARN_GRAMS
from rinkline.textile_studio_scoring import MEMBER_STATUSES as MEMBER_STATUSES
from rinkline.textile_studio_scoring import MEMBER_TIERS as MEMBER_TIERS
from rinkline.textile_studio_scoring import PROJECT_STATUSES as PROJECT_STATUSES
from rinkline.textile_studio_scoring import TENSION_PASS_BP as TENSION_PASS_BP
from rinkline.textile_studio_scoring import YARN_STATUSES as YARN_STATUSES
from rinkline.textile_studio_scoring import booking_fee_cents as booking_fee_cents
from rinkline.textile_studio_scoring import booking_minutes as booking_minutes
from rinkline.textile_studio_scoring import dye_ratio_bp as dye_ratio_bp
from rinkline.textile_studio_scoring import dye_within_range as dye_within_range
from rinkline.textile_studio_scoring import shrinkage_bp as shrinkage_bp
from rinkline.textile_studio_scoring import tension_passes as tension_passes
from rinkline.textile_studio_scoring import warp_ends as warp_ends
from rinkline.textile_studio_scoring import yarn_cost_cents as yarn_cost_cents
from rinkline.textile_studio_scoring import yarn_needed_grams as yarn_needed_grams
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg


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
