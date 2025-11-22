"""Domain layer for safeguarding: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, ref, stamp, status, text

SEVERITIES = ("low", "medium", "high")
CATEGORIES = (
    "neglect",
    "physical",
    "emotional",
    "sexual",
    "bullying",
    "exploitation",
    "unsafe_practice",
    "other",
)
REFERRAL_HOURS = {"high": 24, "medium": 72, "low": 0}
OUTCOMES = (
    "no_further_action",
    "support_plan",
    "referred_statutory",
    "staff_disciplinary",
    "barred",
    "unsubstantiated",
)


def referral_deadline(reported_at: str, severity: str) -> str | None:
    """Statutory referral deadline for a severity, or None for low."""
    if severity not in REFERRAL_HOURS:
        raise ValidationError(f"unknown severity {severity!r}")
    hours = REFERRAL_HOURS[severity]
    if not hours:
        return None
    return format_ts(parse_ts(reported_at, "reported_at") + timedelta(hours=hours))


def is_late_referral(reported_at: str, severity: str, referred_at: str) -> bool:
    """True when a referral missed its computed deadline."""
    deadline = referral_deadline(reported_at, severity)
    return deadline is not None and parse_ts(referred_at, "referred_at") > parse_ts(deadline)


def _validate_case(_store: Store, values: Record) -> None:
    if values["severity"] == "high" and not str(values.get("immediate_action") or "").strip():
        raise ValidationError("high severity needs the immediate action taken")


def _validate_action(store: Store, values: Record) -> None:
    case = store.get("safeguarding_cases", int(values["case_id"]))
    if case["status"] == "closed" and "id" not in values:
        raise ConflictError("case is closed; actions cannot be added")
    if parse_ts(str(values["acted_at"])) < parse_ts(str(case["reported_at"])):
        raise ValidationError("action cannot predate the report")


def _validate_bar(_store: Store, values: Record) -> None:
    if not str(values["reason"]).strip():
        raise ValidationError("a bar needs a recorded reason")


CASE_SPEC = Spec(
    table="safeguarding_cases",
    fields=(
        stamp("reported_at"),
        text("reported_by", max_length=60),
        text("subject_ref", max_length=40),
        text("category", choices=CATEGORIES),
        text("severity", choices=SEVERITIES),
        text("immediate_action", max_length=200, required=False, default=""),
        stamp("referral_deadline_at", required=False),
        stamp("referred_at", required=False),
        text("outcome", choices=OUTCOMES, required=False, default=None),
        text("closed_by", max_length=60, required=False, default=""),
        status("open", ("open", "referred", "monitoring", "closed")),
    ),
    transitions={
        "open": ("referred", "monitoring", "closed"),
        "referred": ("monitoring", "closed"),
        "monitoring": ("referred", "closed"),
    },
    validate=_validate_case,
)

ACTION_SPEC = Spec(
    table="safeguarding_actions",
    fields=(
        ref("case_id"),
        stamp("acted_at"),
        text("acted_by", max_length=60),
        text("action", max_length=200),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_action,
)

BAR_SPEC = Spec(
    table="safeguarding_bars",
    fields=(
        text("person_ref", max_length=40),
        stamp("barred_at"),
        text("reason", max_length=200),
        text("barred_by", max_length=60),
        stamp("lifted_at", required=False),
        text("lift_reason", max_length=200, required=False, default=""),
        status("barred", ("barred", "lifted")),
    ),
    transitions={"barred": ("lifted",)},
    validate=_validate_bar,
)

SPECS = {s.table: s for s in (CASE_SPEC, ACTION_SPEC, BAR_SPEC)}
