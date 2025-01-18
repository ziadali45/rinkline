"""Power skating clinics: edge work, capacity, and assessments.

Rules unique to this slice:
- Clinic capacity is derived, never typed: the smaller of the
  coach-ratio limit for the age band and the sheet-area limit at
  forty square metres per skater. A stored capacity that
  disagrees with its sheet, coaches, and band is refused inside
  the creating transaction.
- Enrolment fills the derived capacity first and waitlists after
  it, in enrolment order. Withdrawing an enrolled skater
  promotes the earliest waitlisted skater in the same
  transaction, so a freed place is never sold twice or lost.
- An assessment scores stride length, edge quality, and speed
  in exact units, weighted into basis points with each
  component capped, so one huge stride cannot mask poor edges.
- Skater names and payments are sensitive: registers and the
  summary need a manager; enrolment and assessment are desk work
  for an operator, and the catalogue and capacity quote are
  viewer-safe.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import open_sheet_window, sheet_area_m2
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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

SPECS = {s.table: s for s in (CLINIC_SPEC, ENROLMENT_SPEC, ASSESSMENT_SPEC)}


# -- service layer ---------------------------------------------------
def schedule_clinic(
    store: Store,
    sheet_id: int,
    coach_name: str,
    focus: str,
    age_band: str,
    starts_at: str,
    ends_at: str,
    coaches: int,
    price_cents: int,
) -> Record:
    """Schedule a clinic; capacity derives from sheet and coaches."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "clinic")
    sheet = store.get("ice_sheets", sheet_id)
    capacity = clinic_capacity(age_band, coaches, sheet_area_m2(sheet))
    row = store.create(
        "power_clinics",
        {
            "sheet_id": sheet_id,
            "coach_name": coach_name,
            "focus": focus,
            "age_band": age_band,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "coaches": coaches,
            "capacity": capacity,
            "price_cents": price_cents,
        },
    )
    row["minutes"] = minutes_between(starts, ends)
    row["area_per_skater_m2"] = AREA_PER_SKATER_M2
    return row


def enrol_skater(store: Store, clinic_id: int, skater_name: str, paid_cents: int) -> Record:
    """Enrol or waitlist in order; the place held is stated."""
    clinic = store.get_in("power_clinics", clinic_id, ("scheduled",), "clinic")
    taken = store.count("power_enrolments", {"clinic_id": clinic_id, "status": "enrolled"})
    place = "enrolled" if taken < int(clinic["capacity"]) else "waitlisted"
    row = store.create(
        "power_enrolments",
        {
            "clinic_id": clinic_id,
            "skater_name": skater_name,
            "paid_cents": paid_cents,
            "status": place,
        },
    )
    waiting = store.list("power_enrolments", where={"clinic_id": clinic_id, "status": "waitlisted"})
    row["waitlist_position"] = (
        [int(item["id"]) for item in waiting].index(int(row["id"])) + 1
        if place == "waitlisted"
        else 0
    )
    row["balance_cents"] = int(clinic["price_cents"]) - paid_cents
    return row


def withdraw_skater(store: Store, enrolment_id: int, at: str) -> Record:
    """Withdraw a place; the earliest waitlisted skater promotes."""
    parse_ts(at, "at")
    enrolment = store.get("power_enrolments", enrolment_id)
    was_enrolled = enrolment["status"] == "enrolled"
    promoted: Record | None = None
    with store.transaction():
        row = store.transition("power_enrolments", enrolment_id, "withdrawn")
        if was_enrolled:
            waiting = store.list(
                "power_enrolments",
                where={"clinic_id": enrolment["clinic_id"], "status": "waitlisted"},
            )
            if waiting:
                promoted = store.transition("power_enrolments", int(waiting[0]["id"]), "enrolled")
    row["promoted_skater"] = promoted["skater_name"] if promoted else None
    return row


def assess_skater(
    store: Store,
    clinic_id: int,
    skater_name: str,
    assessed_at: str,
    stride_cm: int,
    edge_score: int,
    speed_tenths_kmh: int,
) -> Record:
    """Record an assessment with its weighted score computed."""
    parse_ts(assessed_at, "assessed_at")
    score = assessment_bps(stride_cm, edge_score, speed_tenths_kmh)
    row = store.create(
        "power_assessments",
        {
            "clinic_id": clinic_id,
            "skater_name": skater_name,
            "assessed_at": assessed_at,
            "stride_cm": stride_cm,
            "edge_score": edge_score,
            "speed_tenths_kmh": speed_tenths_kmh,
            "score_bps": score,
        },
    )
    row["band"] = "elite" if score >= 8_500 else "developing" if score >= 6_000 else "foundation"
    return row


def clinic_position(store: Store, clinic_id: int) -> Record:
    """Fill, waitlist, and money for one clinic (manager)."""
    clinic = store.get("power_clinics", clinic_id)
    enrolments = store.list("power_enrolments", where={"clinic_id": clinic_id})
    enrolled = [row for row in enrolments if row["status"] == "enrolled"]
    assessments = store.list(
        "power_assessments", where={"clinic_id": clinic_id, "status": "recorded"}
    )
    capacity = int(clinic["capacity"])
    return {
        "clinic_id": clinic_id,
        "focus": clinic["focus"],
        "age_band": clinic["age_band"],
        "capacity": capacity,
        "enrolled": len(enrolled),
        "waitlisted": commands.count_where(enrolments, "status", "waitlisted"),
        "fill_bps": len(enrolled) * 10_000 // capacity if capacity else 0,
        "collected_cents": commands.total_cents(enrolled, "paid_cents"),
        "assessments": len(assessments),
        "best_score_bps": max((int(row["score_bps"]) for row in assessments), default=0),
    }


def power_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Clinics, enrolments, and scores over a window (manager)."""
    clinics = store.between("power_clinics", "starts_at", start, end)
    assessments = store.between(
        "power_assessments", "assessed_at", start, end, where={"status": "recorded"}
    )
    enrolments = store.list("power_enrolments")
    return {
        "clinics": len(clinics),
        "by_focus": commands.counts_by(clinics, "focus", FOCUSES),
        "places_offered": commands.total_cents(clinics, "capacity"),
        "enrolled": commands.count_where(enrolments, "status", "enrolled"),
        "waitlisted": commands.count_where(enrolments, "status", "waitlisted"),
        "assessments": len(assessments),
        "mean_score_bps": (
            commands.total_cents(assessments, "score_bps") // len(assessments) if assessments else 0
        ),
    }


def quote_capacity(age_band: str, coaches: int, area_m2: int) -> Record:
    """Derived capacity for a band, coaches, and area (viewer)."""
    return {
        "age_band": age_band,
        "coaches": coaches,
        "area_m2": area_m2,
        "skaters_per_coach": SKATERS_PER_COACH.get(age_band),
        "capacity": clinic_capacity(age_band, coaches, float(area_m2)),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    focuses=FOCUSES,
    age_bands=AGE_BANDS,
    skaters_per_coach=SKATERS_PER_COACH,
    area_per_skater_m2=AREA_PER_SKATER_M2,
    max_clinic_minutes=MAX_CLINIC_MINUTES,
)
quote = commands.calculator(quote_capacity, "age_band", "coaches:int", "area_m2:int")
schedule = commands.delegate(
    schedule_clinic,
    "sheet_id:int",
    "coach_name",
    "focus",
    "age_band",
    "starts_at:datestr",
    "ends_at:datestr",
    "coaches:int",
    "price_cents:int=0",
)
list_clinics = commands.lister(
    "power_clinics", order="starts_at", filters=("focus", "age_band", "status")
)
complete = commands.transitioner("power_clinics", "completed")
cancel = commands.transitioner("power_clinics", "cancelled")
enrol = commands.delegate(enrol_skater, "clinic_id:int", "skater_name", "paid_cents:int=0")
list_enrolments = commands.lister(
    "power_enrolments", order="id", filters=("status",), int_filters=("clinic_id",)
)
withdraw = commands.delegate(withdraw_skater, "id:int", "at:datestr")
assess = commands.delegate(
    assess_skater,
    "clinic_id:int",
    "skater_name",
    "assessed_at:datestr",
    "stride_cm:int",
    "edge_score:int",
    "speed_tenths_kmh:int",
)
list_assessments = commands.lister(
    "power_assessments",
    order="assessed_at",
    filters=("status",),
    int_filters=("clinic_id",),
)
position = commands.delegate(clinic_position, "clinic_id:int")
summary = commands.delegate(power_summary, "window")

COMMANDS = commands.registry(
    "powerskating",
    ("catalogue", "Focuses, bands, and ratios.", catalogue),
    ("quote", "Derived clinic capacity.", quote),
    ("clinic-add", "Schedule a clinic (manager).", schedule),
    ("clinics", "Clinic register (manager).", list_clinics),
    ("complete", "Complete a clinic (manager).", complete),
    ("cancel", "Cancel a clinic (manager).", cancel),
    ("enrol", "Enrol or waitlist a skater (operator).", enrol),
    ("enrolments", "Enrolment register (manager).", list_enrolments),
    ("withdraw", "Withdraw a place (operator).", withdraw),
    ("assess", "Record an assessment (operator).", assess),
    ("assessments", "Assessment register (manager).", list_assessments),
    ("position", "Clinic fill and money (manager).", position),
    ("summary", "Power skating summary (manager).", summary),
)
