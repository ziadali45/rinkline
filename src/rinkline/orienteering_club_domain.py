"""Domain layer for the orienteering club: courses and controls.

Split from ``orienteering_club_services`` so the declarative
half — pace estimates, score-event penalties, split arithmetic,
validators, and specs — reads separately from the transactional
services; ``orienteering_club`` wires the CLI. Distances are
whole metres, times whole seconds, fees integer cents.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

TERRAINS = ("forest", "park", "urban", "fell")
MAP_SCALES = (5_000, 7_500, 10_000, 15_000)
CLASS_CODES = ("M21", "W21", "M35", "W35", "M50", "W50", "M16", "W16")
FORMATS = ("classic", "sprint", "score", "night")
AREA_STATUSES = ("available", "closed", "remapping", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
COURSE_STATUSES = ("planned", "ready", "retired")
CONTROL_STATUSES = ("placed", "checked", "missing")
EVENT_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
ENTRY_STATUSES = ("entered", "started", "finished", "dnf", "withdrawn")
KIT_KINDS = ("dibber", "control_unit", "start_clock")
KIT_STATUSES = ("available", "in_use", "quarantined", "retired")
# Winning pace in seconds per effective kilometre by class; the
# open classes run fastest, juniors and veterans are handicapped
# by the course length their class is set, not by this table.
PACE_SECONDS_PER_KM = {
    "M21": 300,
    "W21": 330,
    "M35": 330,
    "W35": 360,
    "M50": 390,
    "W50": 420,
    "M16": 360,
    "W16": 390,
}
# Entry fee in cents by format; night events need control
# reflectors and a longer safety cover, so they cost most.
FEE_CENTS = {"classic": 900, "sprint": 700, "score": 800, "night": 1_100}
# Score events dock ten points per started minute over the limit.
OVERTIME_POINTS_PER_MINUTE = 10
# Starts on one course are at least a minute apart so runners
# do not simply follow the competitor ahead of them.
MIN_START_GAP_SECONDS = 60
BATTERY_PASS_BP = 3_000
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
KIT_TRANSITIONS = {
    "available": ("in_use", "quarantined", "retired"),
    "in_use": ("available", "quarantined"),
    "quarantined": ("available", "retired"),
}


def effective_metres(length_m: int, climb_m: int) -> int:
    """Course length with climb folded in: ten metres up, a hundred flat."""
    if length_m < 1 or climb_m < 0:
        raise ValidationError("length_m must be positive and climb_m not negative")
    return length_m + climb_m * 10


def estimated_seconds(length_m: int, climb_m: int, class_code: str) -> int:
    """Estimated winning time for a course in a class, whole seconds."""
    if class_code not in PACE_SECONDS_PER_KM:
        raise ValidationError(f"class_code must be one of {', '.join(CLASS_CODES)}: {class_code!r}")
    return effective_metres(length_m, climb_m) * PACE_SECONDS_PER_KM[class_code] // 1_000


def climb_ratio_bp(length_m: int, climb_m: int) -> int:
    """Climb as basis points of course length, the planner's check."""
    if length_m < 1 or climb_m < 0:
        raise ValidationError("length_m must be positive and climb_m not negative")
    return climb_m * 10_000 // length_m


def overtime_penalty(elapsed_seconds: int, limit_minutes: int) -> int:
    """Score points docked for finishing past a score-event limit."""
    if elapsed_seconds < 0 or limit_minutes < 1:
        raise ValidationError("elapsed must not be negative and limit positive")
    over = elapsed_seconds - limit_minutes * 60
    if over <= 0:
        return 0
    started_minutes = (over + 59) // 60
    return started_minutes * OVERTIME_POINTS_PER_MINUTE


def split_seconds(previous_at: str, punched_at: str) -> int:
    """Seconds between two punches, refusing time travel."""
    seconds = int(
        minutes_between(parse_ts(previous_at, "previous_at"), parse_ts(punched_at, "punched_at"))
        * 60
    )
    if seconds < 0:
        raise ValidationError("punched_at sits before the previous punch")
    return seconds


def event_fee_cents(format_name: str, controls_planned: int) -> int:
    """Entry fee by format, long courses carrying a control levy."""
    if format_name not in FEE_CENTS:
        raise ValidationError(f"format must be one of {', '.join(FORMATS)}: {format_name!r}")
    if controls_planned < 1:
        raise ValidationError("controls_planned must be positive")
    return FEE_CENTS[format_name] + max(0, controls_planned - 20) * 10


def _check_course(store: Store, values: Record) -> None:
    area = store.get("orienteering_areas", int(values["area_id"]))
    if creating(values) and area["status"] in ("closed", "retired"):
        raise ConflictError(f"area is {area['status']}")


def _check_control(store: Store, values: Record) -> None:
    course = store.get("orienteering_courses", int(values["course_id"]))
    if not creating(values):
        return
    if store.count(
        "orienteering_controls",
        {"course_id": course["id"], "control_number": int(values["control_number"])},
    ):
        raise ConflictError(f"control {values['control_number']} already placed on this course")
    if int(values["control_number"]) > int(course["controls_count"]):
        raise ValidationError("control_number exceeds the course's controls_count")


def _check_event(store: Store, values: Record) -> None:
    area = store.get("orienteering_areas", int(values["area_id"]))
    require_order(
        parse_ts(str(values["starts_at"]), "starts_at"),
        parse_ts(str(values["ends_at"]), "ends_at"),
        "orienteering event",
    )
    require_computed(
        values,
        "entry_fee_cents",
        event_fee_cents(str(values["format"]), int(values["controls_planned"])),
    )
    if creating(values) and area["status"] in ("closed", "retired"):
        raise ConflictError(f"area is {area['status']}")


def _check_entry(store: Store, values: Record) -> None:
    event = store.get("orienteering_events", int(values["event_id"]))
    member = store.get("orienteering_members", int(values["member_id"]))
    course = store.get("orienteering_courses", int(values["course_id"]))
    if int(course["area_id"]) != int(event["area_id"]):
        raise ValidationError("course is not in the event's area")
    if not creating(values):
        return
    if event["status"] != "scheduled":
        raise ConflictError(f"event is {event['status']}; entries are closed")
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    live = ("entered", "started")
    if store.count(
        "orienteering_entries",
        {"event_id": event["id"], "member_id": member["id"], "status": live},
    ):
        raise ConflictError("member is already entered in this event")
    if store.count(
        "orienteering_entries",
        {"event_id": event["id"], "dibber_number": int(values["dibber_number"]), "status": live},
    ):
        raise ConflictError(f"dibber {values['dibber_number']} is already issued")
    start = parse_ts(str(values["start_at"]))
    others = store.list(
        "orienteering_entries",
        where={"event_id": event["id"], "course_id": course["id"], "status": live},
    )
    for other in others:
        gap = abs(minutes_between(parse_ts(str(other["start_at"])), start) * 60)
        if gap < MIN_START_GAP_SECONDS:
            raise ConflictError("starts on a course sit at least 60 seconds apart")


def _check_punch(store: Store, values: Record) -> None:
    entry = store.get("orienteering_entries", int(values["entry_id"]))
    control = store.get("orienteering_controls", int(values["control_id"]))
    event = store.get("orienteering_events", int(entry["event_id"]))
    punches = store.list(
        "orienteering_punches",
        where={"entry_id": entry["id"], "status": "recorded"},
        order="punched_at",
    )
    previous_at = str(punches[-1]["punched_at"]) if punches else str(entry["start_at"])
    require_computed(values, "split_seconds", split_seconds(previous_at, str(values["punched_at"])))
    if not creating(values):
        return
    if entry["status"] != "started":
        raise ConflictError(f"entry is {entry['status']}; punches need a start")
    if int(control["course_id"]) != int(entry["course_id"]):
        raise ValidationError("control is not on the entry's course")
    if any(int(row["control_id"]) == int(control["id"]) for row in punches):
        raise ConflictError("control already punched by this entry")
    if event["format"] != "score" and int(control["control_number"]) != len(punches) + 1:
        raise ValidationError(f"next control is {len(punches) + 1} in course order")


def _check_kit_inspection(store: Store, values: Record) -> None:
    store.get("orienteering_kits", int(values["kit_id"]))
    passed = int(values["battery_bp"]) >= BATTERY_PASS_BP and bool(int(values["signal_ok"]))
    require_computed(values, "passed", 1 if passed else 0)


AREA_SPEC = spec(
    "orienteering_areas",
    code=text(max_length=20),
    name=text(max_length=60),
    terrain=text(choices=TERRAINS),
    map_scale=count(minimum=1_000, maximum=50_000),
    status=status("available", AREA_STATUSES),
    unique=("code",),
    transitions={
        "available": ("closed", "remapping", "retired"),
        "closed": ("available", "retired"),
        "remapping": ("available",),
    },
)
MEMBER_SPEC = spec(
    "orienteering_members",
    name=text(),
    class_code=text(choices=CLASS_CODES),
    joined_at=stamp(),
    email=email("email"),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions=MEMBER_TRANSITIONS,
)
COURSE_SPEC = spec(
    "orienteering_courses",
    area_id=ref(),
    name=text(max_length=60),
    class_code=text(choices=CLASS_CODES),
    length_m=count(minimum=500, maximum=30_000),
    climb_m=count(minimum=0, maximum=2_000),
    controls_count=count(minimum=1, maximum=60),
    status=status("planned", COURSE_STATUSES),
    transitions={"planned": ("ready", "retired"), "ready": ("retired",)},
    validate=_check_course,
)
CONTROL_SPEC = spec(
    "orienteering_controls",
    course_id=ref(),
    control_number=count(minimum=1, maximum=60),
    code=count(minimum=31, maximum=999),
    feature=text(max_length=80),
    points=count(minimum=0, maximum=100),
    status=status("placed", CONTROL_STATUSES),
    transitions={"placed": ("checked", "missing"), "checked": ("missing",)},
    validate=_check_control,
)
EVENT_SPEC = spec(
    "orienteering_events",
    area_id=ref(),
    title=text(max_length=80),
    format=text(choices=FORMATS),
    starts_at=stamp(),
    ends_at=stamp(),
    controls_planned=count(minimum=1, maximum=60),
    time_limit_minutes=count(minimum=10, maximum=600),
    entry_fee_cents=money(),
    status=status("scheduled", EVENT_STATUSES),
    transitions={
        "scheduled": ("in_progress", "cancelled"),
        "in_progress": ("completed", "cancelled"),
    },
    validate=_check_event,
)
ENTRY_SPEC = spec(
    "orienteering_entries",
    event_id=ref(),
    member_id=ref(),
    course_id=ref(),
    start_at=stamp(),
    finish_at=stamp(required=False),
    dibber_number=count(minimum=1, maximum=999_999),
    elapsed_seconds=count(minimum=0, maximum=100_000, required=False),
    score_points=count(minimum=0, maximum=10_000, default=0),
    status=status("entered", ENTRY_STATUSES),
    transitions={
        "entered": ("started", "withdrawn"),
        "started": ("finished", "dnf"),
    },
    validate=_check_entry,
)
PUNCH_SPEC = recorded_spec(
    "orienteering_punches",
    entry_id=ref(),
    control_id=ref(),
    punched_at=stamp(),
    split_seconds=count(minimum=0, maximum=100_000),
    validate=_check_punch,
)
KIT_SPEC = spec(
    "orienteering_kits",
    code=text(max_length=20),
    kind=text(choices=KIT_KINDS),
    status=status("available", KIT_STATUSES),
    unique=("code",),
    transitions=KIT_TRANSITIONS,
)
KIT_INSPECTION_SPEC = recorded_spec(
    "orienteering_kit_inspections",
    kit_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    battery_bp=count(minimum=0, maximum=10_000),
    signal_ok=flag(),
    passed=count(minimum=0, maximum=1),
    validate=_check_kit_inspection,
)

SPECS = specs_of(
    AREA_SPEC,
    MEMBER_SPEC,
    COURSE_SPEC,
    CONTROL_SPEC,
    EVENT_SPEC,
    ENTRY_SPEC,
    PUNCH_SPEC,
    KIT_SPEC,
    KIT_INSPECTION_SPEC,
)
