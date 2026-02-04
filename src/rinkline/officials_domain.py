"""Officials domain: constants, pure rules, validators, and specs.

Split from ``officials`` so the declarative half reads separately
from the service and CLI layer; ``officials`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, overlaps, parse_ts, record_window, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

GRADES = ("linesperson", "referee", "senior_referee")
ROLES = ("linesperson", "referee", "goal_judge", "timekeeper")
ROLE_MIN_GRADE = {
    "linesperson": 0,
    "goal_judge": 0,
    "timekeeper": 0,
    "referee": 1,
}
BASE_FEE_CENTS = {
    "linesperson": 4_500,
    "referee": 7_500,
    "goal_judge": 3_000,
    "timekeeper": 3_000,
}
GRADE_UPLIFT_PCT = {"linesperson": 0, "referee": 10, "senior_referee": 25}
TRAVEL_CENTS_PER_KM = 45
MAX_GAMES_PER_DAY = 2
MIN_REST_MINUTES = 90
LIVE = ("assigned", "completed", "paid")


def fee_cents(grade: str, role: str, travel_km: int, is_final: bool) -> int:
    """Exact fee: role base, grade uplift, final premium, travel."""
    if role not in BASE_FEE_CENTS:
        raise ValidationError(f"unknown officiating role {role!r}")
    if grade not in GRADE_UPLIFT_PCT:
        raise ValidationError(f"unknown official grade {grade!r}")
    if travel_km < 0:
        raise ValidationError("travel_km must not be negative")
    base = BASE_FEE_CENTS[role]
    uplift = base * GRADE_UPLIFT_PCT[grade] // 100
    premium = base // 2 if is_final else 0
    return base + uplift + premium + travel_km * TRAVEL_CENTS_PER_KM


def _validate_official(_store: Store, values: Record) -> None:
    certified = parse_ts(str(values["certified_at"]), "certified_at")
    expires = parse_ts(str(values["certification_expires_at"]), "certification_expires_at")
    if expires <= certified:
        raise ValidationError("certification must expire after it was granted")


def _validate_assignment(store: Store, values: Record) -> None:
    official = store.get("officials", int(values["official_id"]))
    if values["status"] == "assigned" and official["status"] != "active":
        raise ConflictError(f"official #{official['id']} is {official['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "official assignment")
    if ends > parse_ts(str(official["certification_expires_at"])):
        raise ConflictError("game ends after the official's certification expires")
    grade_rank = GRADES.index(str(official["grade"]))
    if grade_rank < ROLE_MIN_GRADE[str(values["role"])]:
        raise ConflictError(f"a {official['grade']} may not work as {values['role']}")
    if int(values["is_final"]) and grade_rank < len(GRADES) - 1:
        raise ConflictError("only a senior_referee may work a final")
    same_day = 0
    for other in store.list("official_assignments", where={"official_id": official["id"]}):
        if other["status"] not in LIVE or values.get("id") == other["id"]:
            continue
        other_start, other_end = record_window(other)
        if overlaps(starts, ends, other_start, other_end):
            raise ConflictError(f"overlaps assignment #{other['id']}")
        if other_start.date() != starts.date():
            continue
        same_day += 1
        gap = minutes_between(other_end, starts) if other_end <= starts else None
        if gap is not None and gap < MIN_REST_MINUTES:
            raise ConflictError(
                f"needs {MIN_REST_MINUTES} minutes rest after assignment #{other['id']}"
            )
        gap_before = minutes_between(ends, other_start) if ends <= other_start else None
        if gap_before is not None and gap_before < MIN_REST_MINUTES:
            raise ConflictError(
                f"needs {MIN_REST_MINUTES} minutes rest before assignment #{other['id']}"
            )
    if same_day >= MAX_GAMES_PER_DAY:
        raise ConflictError(f"already working {MAX_GAMES_PER_DAY} games that day")


def _price_assignment(store: Store, values: Record) -> None:
    _validate_assignment(store, values)
    official = store.get("officials", int(values["official_id"]))
    values["fee_cents"] = fee_cents(
        str(official["grade"]),
        str(values["role"]),
        int(values["travel_km"]),
        bool(int(values["is_final"])),
    )


OFFICIAL_SPEC = Spec(
    table="officials",
    fields=(
        text("name"),
        email("email"),
        text("grade", choices=GRADES),
        stamp("certified_at"),
        stamp("certification_expires_at"),
        status("active", ("active", "suspended", "retired")),
    ),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_validate_official,
)

ASSIGNMENT_SPEC = Spec(
    table="official_assignments",
    fields=(
        ref("official_id"),
        text("fixture", max_length=60),
        text("role", choices=ROLES),
        stamp("starts_at"),
        stamp("ends_at"),
        count("travel_km", maximum=2_000, default=0),
        count("is_final", maximum=1, default=0),
        money("fee_cents", default=0),
        money("paid_cents", default=0),
        status("assigned", ("assigned", "completed", "paid", "declined", "cancelled")),
    ),
    transitions={
        "assigned": ("completed", "declined", "cancelled"),
        "completed": ("paid",),
    },
    before_create=_price_assignment,
    before_update=_validate_assignment,
)

SPECS = {spec.table: spec for spec in (OFFICIAL_SPEC, ASSIGNMENT_SPEC)}
