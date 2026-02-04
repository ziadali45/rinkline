"""Netting domain: constants, pure rules, validators, and specs.

Split from ``netting`` so the declarative half reads separately
from the service and CLI layer; ``netting`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

MAX_APERTURE_MM = 40
MAX_BROKEN_STRANDS = 5
INSPECTION_DAYS = 30
REPLACEMENT_AGE_DAYS = 10 * 365
ZONES = ("behind_goals", "sides", "above_glass", "warmup_area")


def section_area_tenths_m2(length_mm: int, height_mm: int) -> int:
    """Section area in tenths of a square metre, exact."""
    if length_mm < 1 or height_mm < 1:
        raise ValidationError("section dimensions must be positive")
    return length_mm * height_mm // 100_000


def inspection_passes(aperture_mm: int, broken_strands: int, fixing_broken: bool) -> bool:
    return (
        aperture_mm <= MAX_APERTURE_MM
        and broken_strands <= MAX_BROKEN_STRANDS
        and not fixing_broken
    )


def _section(store: Store, section_id: int) -> Record:
    return store.get("netting_sections", section_id)


def _validate_section(_store: Store, values: Record) -> None:
    if int(values["aperture_mm"]) > MAX_APERTURE_MM:
        raise ValidationError(
            f"mesh aperture must be at most {MAX_APERTURE_MM} mm for puck protection"
        )
    values["area_tenths_m2"] = section_area_tenths_m2(
        int(values["length_mm"]), int(values["height_mm"])
    )


def _validate_inspection(store: Store, values: Record) -> None:
    section = _section(store, int(values["section_id"]))
    passed = inspection_passes(
        int(values["aperture_mm"]),
        int(values["broken_strands"]),
        bool(values["fixing_broken"]),
    )
    values["result"] = "pass" if passed else "fail"
    if creating(values) and parse_ts(str(values["inspected_at"])) < parse_ts(
        str(section["installed_at"])
    ):
        raise ValidationError("inspected_at cannot precede installed_at")


def _validate_repair(store: Store, values: Record) -> None:
    if not creating(values):
        return
    section = _section(store, int(values["section_id"]))
    if int(values["area_tenths_m2"]) > int(section["area_tenths_m2"]):
        raise ValidationError("repair area exceeds the section area")
    if parse_ts(str(values["repaired_at"])) < parse_ts(str(section["installed_at"])):
        raise ValidationError("repaired_at cannot precede installed_at")


SECTION_SPEC = spec(
    "netting_sections",
    code=text(max_length=20),
    zone=text(choices=ZONES),
    length_mm=count(minimum=100, maximum=100_000),
    height_mm=count(minimum=100, maximum=20_000),
    area_tenths_m2=count(minimum=0, maximum=100_000, default=0),
    aperture_mm=count(minimum=1, maximum=200),
    installed_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_section,
)

INSPECTION_SPEC = spec(
    "netting_inspections",
    section_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    aperture_mm=count(minimum=1, maximum=200),
    broken_strands=count(minimum=0, maximum=1_000),
    fixing_broken=count(minimum=0, maximum=1, default=0),
    result=text(choices=("pass", "fail"), required=False, default="pass"),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

REPAIR_SPEC = spec(
    "netting_repairs",
    section_id=ref(),
    repaired_at=stamp(),
    area_tenths_m2=count(minimum=1, maximum=100_000),
    cost_cents=money(default=0),
    repaired_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_repair,
)

SPECS = {s.table: s for s in (SECTION_SPEC, INSPECTION_SPEC, REPAIR_SPEC)}
