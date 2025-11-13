"""Domain layer for dasher boards: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

POSITIONS = ("straight", "corner", "gate", "bench", "penalty_box")
MATERIALS = ("hdpe", "fibreglass", "timber_core")
LATCHES = ("spring", "magnetic", "manual_bolt")
SPEED_BANDS = ("slow", "medium", "fast")
INSPECTION_INTERVAL_DAYS = 90
IMPACT_BURST_COUNT = 3
IMPACT_BURST_DAYS = 30


def panel_grade(face: int, acrylic: int, fixings: int) -> int:
    """Worst-of-three grade; averages hide the dangerous score."""
    for score in (face, acrylic, fixings):
        if not 0 <= score <= 5:
            raise ValidationError(f"inspection scores run 0-5: {score}")
    return min(face, acrylic, fixings)


def _validate_panel(_store: Store, values: Record) -> None:
    position = str(values["position"])
    latch = values.get("latch_kind")
    if position == "gate" and not latch:
        raise ValidationError("a gate panel must declare its latch_kind")
    if position != "gate" and latch:
        raise ValidationError("only gate panels have a latch_kind")
    height = int(values["height_mm"])
    if not 900 <= height <= 1_300:
        raise ValidationError(f"board height must be 900-1300 mm: {height}")


def _validate_inspection(store: Store, values: Record) -> None:
    panel = store.get("board_panels", int(values["panel_id"]))
    if values["status"] == "recorded" and panel["status"] == "retired":
        raise ConflictError(f"panel {panel['code']} is retired")
    panel_grade(
        int(values["face_score"]), int(values["acrylic_score"]), int(values["fixings_score"])
    )


def _grade_inspection(store: Store, values: Record) -> None:
    _validate_inspection(store, values)
    values["grade"] = panel_grade(
        int(values["face_score"]), int(values["acrylic_score"]), int(values["fixings_score"])
    )


PANEL_SPEC = Spec(
    table="board_panels",
    fields=(
        text("code", max_length=24),
        text("position", choices=POSITIONS),
        text("material", choices=MATERIALS),
        count("height_mm", minimum=1, maximum=3_000),
        text("latch_kind", choices=LATCHES, required=False),
        stamp("installed_at"),
        status("in_service", ("in_service", "out_of_service", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_panel,
)

INSPECTION_SPEC = Spec(
    table="panel_inspections",
    fields=(
        ref("panel_id"),
        stamp("inspected_at"),
        count("face_score", maximum=5),
        count("acrylic_score", maximum=5),
        count("fixings_score", maximum=5),
        count("grade", maximum=5, default=0),
        text("inspector_name", max_length=60),
        text("note", max_length=200, required=False),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    before_create=_grade_inspection,
    before_update=_validate_inspection,
)

IMPACT_SPEC = Spec(
    table="panel_impacts",
    fields=(
        ref("panel_id"),
        stamp("hit_at"),
        text("speed_band", choices=SPEED_BANDS),
        text("description", max_length=200),
        status("logged", ("logged", "void")),
    ),
    transitions={"logged": ("void",)},
)

SPECS = {spec.table: spec for spec in (PANEL_SPEC, INSPECTION_SPEC, IMPACT_SPEC)}
