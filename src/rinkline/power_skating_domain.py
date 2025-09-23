"""Domain layer for power skating: constants, pure rules, validators, specs.

Split from ``power_skating_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import open_sheet_window, sheet_area_m2
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, specs_of

FOCUSES = ("edge_work", "stride", "crossovers", "starts", "stops", "transitions")
AGE_BANDS = ("u9", "u11", "u13", "u15", "u18", "adult")
# Skaters one coach may safely run through edge drills, by band.
SKATERS_PER_COACH = {"u9": 8, "u11": 10, "u13": 12, "u15": 14, "u18": 16, "adult": 16}
AREA_PER_SKATER_M2 = 40
MAX_CLINIC_MINUTES = 120
# Assessment caps: stride centimetres, edge score, speed tenths.
STRIDE_CAP_CM = 300
EDGE_CAP = 10
SPEED_CAP_TENTHS_KMH = 400


def clinic_capacity(age_band: str, coaches: int, area_m2: float) -> int:
    """Derived capacity: coach ratio and sheet area, smaller wins."""
    try:
        ratio = SKATERS_PER_COACH[age_band]
    except KeyError:
        raise ValidationError(f"unknown age band {age_band!r}") from None
    if coaches < 1:
        raise ValidationError("a clinic needs at least one coach")
    if area_m2 <= 0:
        raise ValidationError("area_m2 must be positive")
    return min(coaches * ratio, int(area_m2) // AREA_PER_SKATER_M2)


def assessment_bps(stride_cm: int, edge_score: int, speed_tenths_kmh: int) -> int:
    """Weighted assessment score in basis points, components capped.

    Stride carries forty percent, edge quality forty, speed
    twenty; each component is capped before weighting.
    """
    if stride_cm < 0 or edge_score < 0 or speed_tenths_kmh < 0:
        raise ValidationError("assessment measures must not be negative")
    stride = min(stride_cm, STRIDE_CAP_CM) * 4_000 // STRIDE_CAP_CM
    edge = min(edge_score, EDGE_CAP) * 4_000 // EDGE_CAP
    speed = min(speed_tenths_kmh, SPEED_CAP_TENTHS_KMH) * 2_000 // SPEED_CAP_TENTHS_KMH
    return stride + edge + speed


def _validate_clinic(store: Store, values: Record) -> None:
    if not creating(values):
        # Completing or cancelling must stay possible after the
        # sheet closes; only the window order is re-checked.
        require_order(
            parse_ts(str(values["starts_at"])),
            parse_ts(str(values["ends_at"])),
            "clinic",
        )
        return
    sheet, _starts, _ends, minutes = open_sheet_window(store, values, "clinic")
    if minutes > MAX_CLINIC_MINUTES:
        raise ValidationError(
            f"a power clinic runs at most {MAX_CLINIC_MINUTES} minutes, not {minutes:g}"
        )
    expected = clinic_capacity(
        str(values["age_band"]), int(values["coaches"]), sheet_area_m2(sheet)
    )
    if int(values["capacity"]) != expected:
        raise ValidationError(f"capacity must be the derived {expected}")
    if expected < 1:
        raise ConflictError("sheet area and coaches give this clinic no capacity")


def _validate_enrolment(store: Store, values: Record) -> None:
    if not creating(values):
        return
    clinic = store.get_in("power_clinics", int(values["clinic_id"]), ("scheduled",), "clinic")
    if int(values["paid_cents"]) > int(clinic["price_cents"]):
        raise ValidationError(f"paid_cents passes the clinic price {clinic['price_cents']}")
    siblings = store.list(
        "power_enrolments",
        where={"clinic_id": values["clinic_id"], "skater_name": values["skater_name"]},
    )
    if any(row["status"] in ("enrolled", "waitlisted") for row in siblings):
        raise ConflictError(
            f"{values['skater_name']} already holds a place in clinic #{values['clinic_id']}"
        )
    if values["status"] == "enrolled":
        taken = store.count(
            "power_enrolments",
            {"clinic_id": values["clinic_id"], "status": "enrolled"},
        )
        if taken >= int(clinic["capacity"]):
            raise ConflictError(f"clinic #{clinic['id']} is full at {clinic['capacity']}")


def _validate_assessment(store: Store, values: Record) -> None:
    if not creating(values):
        return
    clinic = store.get("power_clinics", int(values["clinic_id"]))
    assessed = parse_ts(str(values["assessed_at"]))
    if assessed < parse_ts(str(clinic["starts_at"])):
        raise ValidationError("assessed_at cannot precede the clinic start")
    expected = assessment_bps(
        int(values["stride_cm"]),
        int(values["edge_score"]),
        int(values["speed_tenths_kmh"]),
    )
    if int(values["score_bps"]) != expected:
        raise ValidationError(f"score_bps must be the computed {expected}")


CLINIC_SPEC = spec(
    "power_clinics",
    sheet_id=ref(),
    coach_name=text(),
    focus=text(choices=FOCUSES),
    age_band=text(choices=AGE_BANDS),
    starts_at=stamp(),
    ends_at=stamp(),
    coaches=count(minimum=1, maximum=20),
    capacity=count(minimum=0, maximum=500, default=0),
    price_cents=money(default=0),
    status=status("scheduled", ("scheduled", "completed", "cancelled")),
    transitions={"scheduled": ("completed", "cancelled")},
    validate=_validate_clinic,
)

ENROLMENT_SPEC = spec(
    "power_enrolments",
    clinic_id=ref(),
    skater_name=text(),
    paid_cents=money(default=0),
    status=status("enrolled", ("enrolled", "waitlisted", "withdrawn")),
    transitions={"enrolled": ("withdrawn",), "waitlisted": ("enrolled", "withdrawn")},
    validate=_validate_enrolment,
)

ASSESSMENT_SPEC = spec(
    "power_assessments",
    clinic_id=ref(),
    skater_name=text(),
    assessed_at=stamp(),
    stride_cm=count(minimum=0, maximum=600),
    edge_score=count(minimum=0, maximum=10),
    speed_tenths_kmh=count(minimum=0, maximum=800),
    score_bps=count(minimum=0, maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_assessment,
)

SPECS = specs_of(CLINIC_SPEC, ENROLMENT_SPEC, ASSESSMENT_SPEC)
