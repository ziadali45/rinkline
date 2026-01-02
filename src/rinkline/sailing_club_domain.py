"""Domain layer for the sailing club: boats, races, handicaps.

Split from ``sailing_club_services`` so the declarative half —
corrected times, boat speed, inspection marks, validators, and
specs — reads separately from the transactional services;
``sailing_club`` wires the CLI. Distances are tenths of a
nautical mile, sail areas tenths of a square metre, handicaps
basis points, and money integer cents.
Reports live in ``sailing_club_reports``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sailing_club_scoring import BOAT_CLASSES as BOAT_CLASSES
from rinkline.sailing_club_scoring import HANDICAP_BP as HANDICAP_BP
from rinkline.sailing_club_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.sailing_club_scoring import LEVEL_SURCHARGE_BP as LEVEL_SURCHARGE_BP
from rinkline.sailing_club_scoring import LEVELS as LEVELS
from rinkline.sailing_club_scoring import MIN_CREW as MIN_CREW
from rinkline.sailing_club_scoring import PATCH_CENTS_PER_DM2 as PATCH_CENTS_PER_DM2
from rinkline.sailing_club_scoring import PLACE_POINTS as PLACE_POINTS
from rinkline.sailing_club_scoring import RIG_TENSION_WINDOW_BP as RIG_TENSION_WINDOW_BP
from rinkline.sailing_club_scoring import SAIL_KINDS as SAIL_KINDS
from rinkline.sailing_club_scoring import boat_fee_cents as boat_fee_cents
from rinkline.sailing_club_scoring import boat_minutes as boat_minutes
from rinkline.sailing_club_scoring import corrected_seconds as corrected_seconds
from rinkline.sailing_club_scoring import crew_ok as crew_ok
from rinkline.sailing_club_scoring import patch_cost_cents as patch_cost_cents
from rinkline.sailing_club_scoring import place_points as place_points
from rinkline.sailing_club_scoring import rig_ok as rig_ok
from rinkline.sailing_club_scoring import speed_knots_x100 as speed_knots_x100
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

BOAT_STATUSES = ("ready", "maintenance", "laid_up", "retired")
SAILING_MEMBER_STATUSES = ("active", "suspended", "left")
SAILING_BOOKING_STATUSES = ("booked", "checked_out", "returned", "cancelled", "no_show")
RACE_STATUSES = ("scheduled", "sailed", "abandoned")
ENTRY_STATUSES = ("entered", "finished", "retired", "disqualified")
SAIL_STATUSES = ("in_use", "repair", "retired")
MOORING_STATUSES = ("free", "occupied", "maintenance", "retired")
BOAT_TRANSITIONS = {
    "ready": ("maintenance", "laid_up", "retired"),
    "maintenance": ("ready", "laid_up", "retired"),
    "laid_up": ("ready", "maintenance", "retired"),
}
SAILING_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
SAILING_BOOKING_TRANSITIONS = {
    "booked": ("checked_out", "cancelled", "no_show"),
    "checked_out": ("returned",),
}
RACE_TRANSITIONS = {"scheduled": ("sailed", "abandoned")}
ENTRY_TRANSITIONS = {"entered": ("finished", "retired", "disqualified")}
SAIL_TRANSITIONS = {"in_use": ("repair", "retired"), "repair": ("in_use", "retired")}
MOORING_TRANSITIONS = {
    "free": ("occupied", "maintenance", "retired"),
    "occupied": ("free", "maintenance"),
    "maintenance": ("free", "retired"),
}


def _check_booking(store: Store, values: Record) -> None:
    boat = store.get("sailing_boats", int(values["boat_id"]))
    member = store.get("sailing_members", int(values["member_id"]))
    minutes = boat_minutes(str(values["starts_at"]), str(values["ends_at"]))
    fee = boat_fee_cents(minutes, str(boat["boat_class"]), str(member["level"]))
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if boat["status"] != "ready":
        raise ConflictError(f"boat is {boat['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    if not crew_ok(str(boat["boat_class"]), int(values["crew"])):
        raise ConflictError(
            f"{boat['boat_class']} needs crew of {MIN_CREW[str(boat['boat_class'])]}"
        )
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("boat_id", "boat"), ("member_id", "member")):
        clash = store.overlapping(
            "sailing_bookings", starts, ends, where={field: int(values[field])}
        )
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_entry(store: Store, values: Record) -> None:
    race = store.get("sailing_races", int(values["race_id"]))
    boat = store.get("sailing_boats", int(values["boat_id"]))
    store.get("sailing_members", int(values["helm_id"]))
    if creating(values) and race["status"] != "scheduled":
        raise ConflictError(f"race is {race['status']}")
    if creating(values) and str(boat["boat_class"]) != str(race["boat_class"]):
        raise ValidationError("boat class does not match the race")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("sailing_boats", int(values["boat_id"]))
    require_computed(values, "passed", 1 if rig_ok(int(values["rig_tension_bp"])) else 0)


def _check_repair(store: Store, values: Record) -> None:
    sail = store.get("sailing_sails", int(values["sail_id"]))
    cost = patch_cost_cents(str(sail["kind"]), int(values["patch_dm2"]))
    require_computed(values, "cost_cents", cost)


BOAT_SPEC = spec(
    "sailing_boats",
    code=text(max_length=20),
    name=text(max_length=60),
    boat_class=text(choices=BOAT_CLASSES),
    sail_area_m2_x10=count(minimum=10, maximum=5_000),
    status=status("ready", BOAT_STATUSES),
    unique=("code",),
    transitions=BOAT_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "sailing_members",
    name=text(),
    email=email("email"),
    level=text(choices=LEVELS),
    joined_at=stamp(),
    status=status("active", SAILING_MEMBER_STATUSES),
    transitions=SAILING_MEMBER_TRANSITIONS,
    unique=("email",),
)
BOOKING_SPEC = spec(
    "sailing_bookings",
    boat_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    crew=count(minimum=1, maximum=30),
    ends_at=stamp(),
    fee_cents=money(),
    status=status("booked", SAILING_BOOKING_STATUSES),
    validate=_check_booking,
    transitions=SAILING_BOOKING_TRANSITIONS,
)
RACE_SPEC = spec(
    "sailing_races",
    title=text(max_length=80),
    boat_class=text(choices=BOAT_CLASSES),
    starts_at=stamp(),
    ends_at=stamp(),
    course_nm_x10=count(minimum=1, maximum=10_000),
    status=status("scheduled", RACE_STATUSES),
    transitions=RACE_TRANSITIONS,
)
ENTRY_SPEC = spec(
    "sailing_entries",
    race_id=ref(),
    boat_id=ref(),
    helm_id=ref(),
    elapsed_seconds=count(minimum=0, maximum=1_000_000, default=0),
    corrected_seconds=count(minimum=0, maximum=1_000_000, default=0),
    status=status("entered", ENTRY_STATUSES),
    transitions=ENTRY_TRANSITIONS,
    validate=_check_entry,
)
INSPECTION_SPEC = recorded_spec(
    "sailing_inspections",
    boat_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    rig_tension_bp=count(minimum=0, maximum=10_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)
SAIL_SPEC = spec(
    "sailing_sails",
    code=text(max_length=20),
    boat_id=ref(),
    kind=text(choices=SAIL_KINDS),
    area_m2_x10=count(minimum=10, maximum=5_000),
    status=status("in_use", SAIL_STATUSES),
    unique=("code",),
    transitions=SAIL_TRANSITIONS,
)
REPAIR_SPEC = recorded_spec(
    "sailing_repairs",
    sail_id=ref(),
    repaired_at=stamp(),
    repairer_name=text(),
    patch_dm2=count(minimum=1, maximum=10_000),
    cost_cents=money(),
    validate=_check_repair,
)
MOORING_SPEC = spec(
    "sailing_moorings",
    code=text(max_length=20),
    name=text(max_length=60),
    depth_m_x10=count(minimum=1, maximum=500),
    status=status("free", MOORING_STATUSES),
    unique=("code",),
    transitions=MOORING_TRANSITIONS,
)
OUTING_SPEC = recorded_spec(
    "sailing_outings",
    boat_id=ref(),
    member_id=ref(),
    departed_at=stamp(),
    returned_at=stamp(),
    distance_nm_x10=count(minimum=0, maximum=10_000),
)

ASSIGNMENT_STATUSES = ("active", "released")


def _check_assignment(store: Store, values: Record) -> None:
    mooring = store.get("sailing_moorings", int(values["mooring_id"]))
    store.get("sailing_boats", int(values["boat_id"]))
    if not creating(values):
        return
    if mooring["status"] != "free":
        raise ConflictError(f"mooring is {mooring['status']}")
    active = store.count(
        "sailing_mooring_assignments",
        {"boat_id": int(values["boat_id"]), "status": "active"},
    )
    if active:
        raise ConflictError("boat already holds an active mooring")


ASSIGNMENT_SPEC = spec(
    "sailing_mooring_assignments",
    mooring_id=ref(),
    boat_id=ref(),
    assigned_at=stamp(),
    status=status("active", ASSIGNMENT_STATUSES),
    transitions={"active": ("released",)},
    validate=_check_assignment,
)

SPECS = specs_of(
    BOAT_SPEC,
    MEMBER_SPEC,
    BOOKING_SPEC,
    RACE_SPEC,
    ENTRY_SPEC,
    INSPECTION_SPEC,
    SAIL_SPEC,
    REPAIR_SPEC,
    MOORING_SPEC,
    OUTING_SPEC,
    ASSIGNMENT_SPEC,
)
