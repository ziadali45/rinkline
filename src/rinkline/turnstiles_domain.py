"""Domain layer for turnstiles: constants, pure rules, validators, specs.

Split from ``turnstiles`` so the declarative half reads separately
from the transactional service functions; ``turnstiles`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import overlaps, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

LANE_KINDS = ("entry", "exit", "bidirectional", "accessible")
ALARM_KINDS = ("tailgate", "forced", "wrong_way", "jam")
CLOSURE_REASONS = ("maintenance", "event", "fault", "cleaning", "other")
VARIANCE_TOLERANCE_PCT = 2
ALARM_FLAG_COUNT = 3


def variance_pct(counted: int, admitted: int) -> int:
    """Signed variance in whole percent of admissions, exact floor."""
    if admitted < 1:
        raise ValidationError("admitted must be at least 1 to reconcile")
    return (counted - admitted) * 100 // admitted


def occupancy(entries: int, exits: int) -> int:
    """People inside; negative means a counting fault, reported."""
    return entries - exits


def throughput_per_hour(counted: int, start: datetime, end: datetime) -> int:
    """Counted entries per whole window hour, exact floor."""
    hours = int((end - start).total_seconds() // 3600)
    if hours < 1:
        raise ValidationError("window must cover at least one whole hour")
    return counted // hours


def _validate_reading(store: Store, values: Record) -> None:
    lane = store.get("turnstile_lanes", int(values["lane_id"]))
    if lane["status"] == "out_of_service" and "id" not in values:
        raise ConflictError(f"lane {lane['code']} is out of service")
    # Entry and exit counters are separate dials on the same lane;
    # each is checked against its own previous reading only.
    previous = store.latest(
        "turnstile_readings",
        where={"lane_id": values["lane_id"], "direction": values["direction"]},
        order="recorded_at",
    )
    if (
        previous is not None
        and "id" not in values
        and int(values["counter"]) < int(previous["counter"])
    ):
        raise ValidationError("counter went backwards; record a reset with a reason")
    if "id" not in values:
        recorded = parse_ts(str(values["recorded_at"]))
        for closure in store.list(
            "turnstile_closures", where={"lane_id": values["lane_id"], "status": "planned"}
        ):
            if parse_ts(str(closure["starts_at"])) <= recorded < parse_ts(str(closure["ends_at"])):
                raise ConflictError(f"lane {lane['code']} is closed at that time")


def _validate_closure(store: Store, values: Record) -> None:
    starts, ends = parse_ts(str(values["starts_at"])), parse_ts(str(values["ends_at"]))
    if ends <= starts:
        raise ValidationError("closure ends_at must be after starts_at")
    for other in store.list(
        "turnstile_closures", where={"lane_id": values["lane_id"], "status": "planned"}
    ):
        if other["id"] == values.get("id"):
            continue
        if overlaps(
            starts, ends, parse_ts(str(other["starts_at"])), parse_ts(str(other["ends_at"]))
        ):
            raise ConflictError("closure overlaps another closure for that lane")


LANE_SPEC = spec(
    "turnstile_lanes",
    code=text(max_length=20),
    location=text(max_length=60),
    kind=text(choices=LANE_KINDS),
    status=status("in_service", ("in_service", "out_of_service", "removed")),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "removed"),
        "out_of_service": ("in_service", "removed"),
    },
)

READING_SPEC = spec(
    "turnstile_readings",
    lane_id=ref(),
    recorded_at=stamp(),
    counter=count(maximum=100_000_000),
    direction=text(choices=("entry", "exit")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

ALARM_SPEC = spec(
    "turnstile_alarms",
    lane_id=ref(),
    alarmed_at=stamp(),
    kind=text(choices=ALARM_KINDS),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

RESET_SPEC = spec(
    "turnstile_resets",
    lane_id=ref(),
    reset_at=stamp(),
    counter_before=count(maximum=100_000_000),
    reason=text(max_length=120),
    reset_by=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

CLOSURE_SPEC = spec(
    "turnstile_closures",
    lane_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    reason=text(choices=CLOSURE_REASONS),
    note=text(max_length=120, required=False, default=""),
    status=status("planned", ("planned", "cancelled", "done")),
    transitions={"planned": ("cancelled", "done")},
    validate=_validate_closure,
)

SPECS = {s.table: s for s in (LANE_SPEC, READING_SPEC, ALARM_SPEC, RESET_SPEC, CLOSURE_SPEC)}
