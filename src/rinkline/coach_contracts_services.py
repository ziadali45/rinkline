"""Service layer for coach_contracts: specs, pure rules, and domain logic.

Split from ``coach_contracts`` (coach contracts: notice, buyout, and session guarantees) so the
declarative and transactional half reads separately from the CLI
wiring; ``coach_contracts`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

CONTRACT_KINDS = ("head_coach", "assistant", "goalie_coach", "skills_coach", "academy_lead")
REVIEW_CRITERIA = ("session_quality", "athlete_progress", "safeguarding", "availability")
IMPROVEMENT_FLOOR_BASIS_POINTS = 6_000
MIN_NOTICE_DAYS = 14
MAX_NOTICE_DAYS = 180
CONTRACT_STATUSES = ("active", "notice", "ended", "terminated")


def weekly_rate_cents(sessions_per_week: int, session_fee_cents: int) -> int:
    """Guaranteed weekly pay from sessions and the session fee."""
    if sessions_per_week < 1:
        raise ValidationError("sessions_per_week must be positive")
    if session_fee_cents < 1:
        raise ValidationError("session_fee_cents must be positive")
    return sessions_per_week * session_fee_cents


def buyout_cents(weekly_rate: int, notice_days: int, notice_given_at: str, ends_at: str) -> int:
    """Pay for unworked notice when a contract ends early.

    Notice runs from the day it is given; ending before the
    notice period expires buys out the remaining days at the
    weekly rate pro-rated by day, rounded up to the cent.
    """
    if weekly_rate < 1:
        raise ValidationError("weekly_rate must be positive")
    if not MIN_NOTICE_DAYS <= notice_days <= MAX_NOTICE_DAYS:
        raise ValidationError(f"notice_days must be {MIN_NOTICE_DAYS}-{MAX_NOTICE_DAYS}")
    given = parse_ts(notice_given_at, "notice_given_at")
    ends = parse_ts(ends_at, "ends_at")
    if ends < given:
        raise ValidationError("ends_at cannot precede the notice being given")
    notice_expires = given + timedelta(days=notice_days)
    if ends >= notice_expires:
        return 0
    remaining_days = (notice_expires - ends).days
    return (weekly_rate * remaining_days + 6) // 7


def guaranteed_pay_cents(
    sessions_delivered: int, sessions_guaranteed: int, session_fee_cents: int
) -> int:
    """A quiet week still pays the guaranteed sessions."""
    if sessions_delivered < 0 or sessions_guaranteed < 1:
        raise ValidationError("sessions must not be negative and guarantee positive")
    if session_fee_cents < 1:
        raise ValidationError("session_fee_cents must be positive")
    return max(sessions_delivered, sessions_guaranteed) * session_fee_cents


def _check_contract(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "coach contract")
    expected = weekly_rate_cents(int(values["sessions_per_week"]), int(values["session_fee_cents"]))
    if int(values["weekly_rate_cents"]) != expected:
        raise ValidationError(f"weekly_rate_cents must be the computed {expected}")
    coach = store.get("coaches", int(values["coach_id"]))
    if coach["status"] == "retired":
        raise ConflictError(f"coach {coach['name']!r} is retired")
    if not creating(values):
        return
    safeguarding = [
        row
        for row in store.list("coach_certifications", where={"coach_id": values["coach_id"]})
        if row["kind"] == "safeguarding" and row["status"] in ("recorded", "verified")
    ]
    if safeguarding:
        earliest = min(parse_ts(str(row["issued_at"])) for row in safeguarding)
        if starts < earliest:
            raise ConflictError(
                "contract starts before the coach's safeguarding certificate was issued"
            )
    for other in store.list("coach_contracts", where={"coach_id": values["coach_id"]}):
        if other["status"] in ("ended", "terminated"):
            continue
        overlap = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if overlap:
            raise ConflictError(
                f"coach already holds live contract #{other['id']} over that window"
            )


def _check_session_week(store: Store, values: Record) -> None:
    if not creating(values):
        return
    contract = store.get_in(
        "coach_contracts", int(values["contract_id"]), ("active", "notice"), "contract"
    )
    week_start = parse_ts(str(values["week_starts_at"]), "week_starts_at")
    if not parse_ts(str(contract["starts_at"])) <= week_start <= parse_ts(str(contract["ends_at"])):
        raise ConflictError("session week sits outside the contract window")
    expected = guaranteed_pay_cents(
        int(values["sessions_delivered"]),
        int(contract["sessions_per_week"]),
        int(contract["session_fee_cents"]),
    )
    if int(values["pay_cents"]) != expected:
        raise ValidationError(f"pay_cents must be the computed {expected}")
    for other in store.list(
        "contract_session_weeks", where={"contract_id": values["contract_id"], "status": "recorded"}
    ):
        if other["week_starts_at"] == values["week_starts_at"]:
            raise ConflictError("that contract week is already recorded")


def _check_review(store: Store, values: Record) -> None:
    if not creating(values):
        return
    contract = store.get("coach_contracts", int(values["contract_id"]))
    reviewed = parse_ts(str(values["reviewed_at"]), "reviewed_at")
    if reviewed < parse_ts(str(contract["starts_at"])):
        raise ValidationError("review predates the contract starting")
    expected_plan = 1 if int(values["score_basis_points"]) < IMPROVEMENT_FLOOR_BASIS_POINTS else 0
    if int(values["improvement_plan"]) != expected_plan:
        raise ValidationError(f"improvement_plan must be the derived {expected_plan}")


CONTRACT_SPEC = spec(
    "coach_contracts",
    coach_id=ref(),
    kind=text(choices=CONTRACT_KINDS),
    sessions_per_week=count(minimum=1, maximum=30),
    session_fee_cents=money(maximum=100_000),
    weekly_rate_cents=money(maximum=3_000_000),
    notice_days=count(minimum=MIN_NOTICE_DAYS, maximum=MAX_NOTICE_DAYS),
    starts_at=stamp(),
    ends_at=stamp(),
    notice_given_at=stamp(required=False),
    buyout_cents=money(default=0),
    status=status("active", CONTRACT_STATUSES),
    transitions={
        "active": ("notice", "ended", "terminated"),
        "notice": ("ended", "terminated"),
    },
    validate=_check_contract,
)

SESSION_WEEK_SPEC = recorded_spec(
    "contract_session_weeks",
    contract_id=ref(),
    week_starts_at=stamp(),
    sessions_delivered=count(maximum=40),
    pay_cents=money(),
    validate=_check_session_week,
)

REVIEW_SPEC = recorded_spec(
    "contract_reviews",
    contract_id=ref(),
    reviewed_at=stamp(),
    criterion=text(choices=REVIEW_CRITERIA),
    score_basis_points=count(maximum=10_000),
    improvement_plan=count(maximum=1, default=0),
    reviewer_name=text(max_length=80),
    validate=_check_review,
)

NOTICE_SPEC = recorded_spec(
    "contract_notices",
    contract_id=ref(),
    given_at=stamp(),
    given_by=text(choices=("coach", "rink")),
    reason=text(max_length=300),
)

SPECS = specs_of(CONTRACT_SPEC, SESSION_WEEK_SPEC, REVIEW_SPEC, NOTICE_SPEC)
