"""Domain layer for rigging.

Constants and rules: working-limit arithmetic, load validators, and specs.

Split from ``rigging`` so the declarative half reads separately
from the service and CLI half; ``rigging`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

SAFETY_DIVISOR = 2
INSPECTION_DAYS = 365
EQUIPMENT = ("lighting_truss", "speaker_array", "banner", "scoreboard_rig", "camera", "other")


def working_limit_tenths_kg(rated_kg: int) -> int:
    if rated_kg < 1:
        raise ValidationError("rated_kg must be at least 1")
    return rated_kg * 10 // SAFETY_DIVISOR


def utilisation_bps(rated_kg: int, load_tenths_kg: int) -> int:
    limit = working_limit_tenths_kg(rated_kg)
    if load_tenths_kg < 0:
        raise ValidationError("load must not be negative")
    return load_tenths_kg * 10_000 // limit


def _point(store: Store, point_id: int) -> Record:
    return store.get("rigging_points", point_id)


def current_load_tenths_kg(store: Store, point_id: int) -> int:
    return sum(
        int(row["load_tenths_kg"])
        for row in store.list("rigging_loads", where={"point_id": point_id})
        if row["status"] == "hung"
    )


def _validate_point(_store: Store, values: Record) -> None:
    if int(values["rated_kg"]) < 50:
        raise ValidationError("a rigging point is rated at least 50 kg")


def _validate_load(store: Store, values: Record) -> None:
    if not creating(values):
        return
    point = _point(store, int(values["point_id"]))
    if point["status"] != "in_service":
        raise ConflictError(f"point #{point['id']} is {point['status']}")
    hung_at = parse_ts(str(values["hung_at"]), "hung_at")
    inspected = parse_ts(str(point["inspected_at"]))
    if hung_at > inspected + timedelta(days=INSPECTION_DAYS):
        raise ConflictError(f"point #{point['id']} inspection lapsed before this load")
    if hung_at > parse_ts(str(values["rigger_qualified_until"])):
        raise ConflictError("the rigger's qualification has expired")
    limit = working_limit_tenths_kg(int(point["rated_kg"]))
    total = current_load_tenths_kg(store, int(point["id"])) + int(values["load_tenths_kg"])
    if total > limit:
        raise ValidationError(
            f"point working limit is {limit} tenths kg; this load takes it to "
            f"{total}, over by {total - limit}"
        )


def _validate_inspection(store: Store, values: Record) -> None:
    point = _point(store, int(values["point_id"]))
    if parse_ts(str(values["inspected_at"])) < parse_ts(str(point["installed_at"])):
        raise ValidationError("inspected_at cannot precede installed_at")
    if values["result"] == "fail" and not str(values["defect"]).strip():
        raise ValidationError("a failed inspection names the defect")


POINT_SPEC = spec(
    "rigging_points",
    code=text(max_length=20),
    location=text(max_length=80),
    rated_kg=count(minimum=50, maximum=10_000),
    installed_at=stamp(),
    inspected_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_point,
)

LOAD_SPEC = spec(
    "rigging_loads",
    point_id=ref(),
    equipment=text(choices=EQUIPMENT),
    description=text(max_length=120),
    load_tenths_kg=count(minimum=1, maximum=100_000),
    hung_at=stamp(),
    struck_at=stamp(required=False),
    rigger_name=text(),
    rigger_qualified_until=stamp(),
    status=status("hung", ("hung", "struck")),
    transitions={"hung": ("struck",)},
    validate=_validate_load,
)

INSPECTION_SPEC = spec(
    "rigging_inspections",
    point_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    result=text(choices=("pass", "fail")),
    defect=text(max_length=300, required=False, default=""),
    shock_load=count(minimum=0, maximum=1, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

SPECS = {s.table: s for s in (POINT_SPEC, LOAD_SPEC, INSPECTION_SPEC)}
