"""Service layer for power skating: transactional domain logic.

Constants, pure rules, validators, and specs live in
``power_skating_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.power_skating_domain import AGE_BANDS as AGE_BANDS
from rinkline.power_skating_domain import AREA_PER_SKATER_M2 as AREA_PER_SKATER_M2
from rinkline.power_skating_domain import ASSESSMENT_SPEC as ASSESSMENT_SPEC
from rinkline.power_skating_domain import CLINIC_SPEC as CLINIC_SPEC
from rinkline.power_skating_domain import EDGE_CAP as EDGE_CAP
from rinkline.power_skating_domain import ENROLMENT_SPEC as ENROLMENT_SPEC
from rinkline.power_skating_domain import FOCUSES as FOCUSES
from rinkline.power_skating_domain import MAX_CLINIC_MINUTES as MAX_CLINIC_MINUTES
from rinkline.power_skating_domain import SKATERS_PER_COACH as SKATERS_PER_COACH
from rinkline.power_skating_domain import SPECS as SPECS
from rinkline.power_skating_domain import SPEED_CAP_TENTHS_KMH as SPEED_CAP_TENTHS_KMH
from rinkline.power_skating_domain import STRIDE_CAP_CM as STRIDE_CAP_CM
from rinkline.power_skating_domain import assessment_bps as assessment_bps
from rinkline.power_skating_domain import clinic_capacity as clinic_capacity
from rinkline.sheets import sheet_area_m2
from rinkline.store import Record, Store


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
