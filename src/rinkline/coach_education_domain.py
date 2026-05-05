"""Coach education domain: constants, pure rules, validators, and specs.

Split from ``coach_education`` so the declarative half reads separately
from the service and CLI layer; ``coach_education`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text
from rinkline.store_spec import specs_of

VALIDITY_DAYS: dict[str, int] = {
    "coaching_level": 1_095,
    "first_aid": 730,
    "safeguarding": 1_095,
    "concussion": 365,
    "background_check": 730,
}
REQUIRED_KINDS = tuple(VALIDITY_DAYS)
LIVE_STATUSES = ("recorded", "verified", "suspended")

REQUIRED_CREDITS = 20
CREDIT_WINDOW_DAYS = 365
MAX_COURSE_CREDITS = 40


def is_current(certificate: Record, at: str) -> bool:
    moment = parse_ts(at, "at")
    return (
        certificate["status"] == "verified"
        and parse_ts(str(certificate["issued_at"])) <= moment
        and moment < parse_ts(str(certificate["expires_at"]))
    )


def _validate_education(store: Store, values: Record) -> None:
    coach = store.get("coaches", int(values["coach_id"]))
    course = str(values["course_name"]).strip().lower()
    completed = parse_ts(str(values["completed_at"]), "completed_at")
    for other in store.list("coach_education", where={"coach_id": coach["id"]}):
        if other["id"] == values.get("id"):
            continue
        same_course = str(other["course_name"]).strip().lower() == course
        same_day = parse_ts(str(other["completed_at"])).date() == completed.date()
        if same_course and same_day:
            raise ConflictError(
                f"coach already recorded {values['course_name']!r} on {completed.date()}"
            )


EDUCATION_SPEC = Spec(
    table="coach_education",
    fields=(
        ref("coach_id"),
        text("course_name", 120),
        text("provider", 120),
        count("credits", minimum=1, maximum=MAX_COURSE_CREDITS),
        stamp("completed_at"),
        text("certificate_ref", 60, required=False, default=""),
        status("recorded", ("recorded", "verified", "rejected")),
        text("verified_by", required=False),
        stamp("verified_at", required=False),
    ),
    transitions={"recorded": ("verified", "rejected")},
    before_create=_validate_education,
)

SPECS = specs_of(EDUCATION_SPEC)
