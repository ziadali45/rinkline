"""Domain layer for sleds.

Constants and rules: bucket and blade-spacing rules, fitting validators, and specs.

Split from ``sleds`` so the declarative half reads separately
from the service and CLI half; ``sleds`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

BUCKET_CLEARANCE_MIN_MM = 10
BUCKET_CLEARANCE_MAX_MM = 40
BLADE_SPACING_MIN_MM = 30
BLADE_SPACING_MAX_MM = 40
INSPECTION_DAYS = 30
FRAME_MATERIALS = ("aluminium", "steel", "titanium")


def bucket_fits(hip_width_mm: int, bucket_width_mm: int) -> bool:
    clearance = bucket_width_mm - hip_width_mm
    return BUCKET_CLEARANCE_MIN_MM <= clearance <= BUCKET_CLEARANCE_MAX_MM


def blade_spacing_legal(spacing_mm: int) -> bool:
    return BLADE_SPACING_MIN_MM <= spacing_mm <= BLADE_SPACING_MAX_MM


def _sled(store: Store, sled_id: int) -> Record:
    return store.get("para_sleds", sled_id)


def _validate_sled(_store: Store, values: Record) -> None:
    if not blade_spacing_legal(int(values["blade_spacing_mm"])):
        raise ValidationError(
            f"blade spacing must be {BLADE_SPACING_MIN_MM}-{BLADE_SPACING_MAX_MM} mm"
        )


def _validate_fitting(store: Store, values: Record) -> None:
    sled = _sled(store, int(values["sled_id"]))
    if not bucket_fits(int(values["hip_width_mm"]), int(sled["bucket_width_mm"])):
        clearance = int(sled["bucket_width_mm"]) - int(values["hip_width_mm"])
        raise ValidationError(
            f"bucket clearance is {clearance} mm; fitting needs "
            f"{BUCKET_CLEARANCE_MIN_MM}-{BUCKET_CLEARANCE_MAX_MM} mm"
        )
    values["clearance_mm"] = int(sled["bucket_width_mm"]) - int(values["hip_width_mm"])
    if creating(values) and sled["status"] != "available":
        raise ConflictError(f"sled #{sled['id']} is {sled['status']}, not available")


def _validate_inspection(store: Store, values: Record) -> None:
    sled = _sled(store, int(values["sled_id"]))
    if parse_ts(str(values["inspected_at"])) < parse_ts(str(sled["acquired_at"])):
        raise ValidationError("inspected_at cannot precede acquired_at")
    if values["result"] == "cracked" and not str(values["notes"]).strip():
        raise ValidationError("a cracked frame inspection names the weld")


SLED_SPEC = spec(
    "para_sleds",
    code=text(max_length=20),
    frame_material=text(choices=FRAME_MATERIALS),
    bucket_width_mm=count(minimum=200, maximum=600),
    blade_spacing_mm=count(minimum=1, maximum=200),
    acquired_at=stamp(),
    status=status("available", ("available", "issued", "repair", "retired")),
    transitions={
        "available": ("issued", "repair", "retired"),
        "issued": ("available", "repair"),
        "repair": ("available", "retired"),
    },
    validate=_validate_sled,
)

FITTING_SPEC = spec(
    "sled_fittings",
    sled_id=ref(),
    athlete_name=text(),
    hip_width_mm=count(minimum=150, maximum=600),
    clearance_mm=count(minimum=0, maximum=200, default=0),
    fitted_at=stamp(),
    fitted_by=text(),
    status=status("fitted", ("fitted", "superseded")),
    transitions={"fitted": ("superseded",)},
    validate=_validate_fitting,
)

INSPECTION_SPEC = spec(
    "sled_inspections",
    sled_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    result=text(choices=("pass", "repair_needed", "cracked")),
    notes=text(max_length=300, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

SPECS = {s.table: s for s in (SLED_SPEC, FITTING_SPEC, INSPECTION_SPEC)}
