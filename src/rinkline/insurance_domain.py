"""Domain layer for insurance: constants, pure rules, validators, specs.

Split from ``insurance`` so the declarative half reads separately
from the transactional service functions; ``insurance`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

COVERS = (
    "public_liability",
    "property",
    "plant_breakdown",
    "business_interruption",
    "event_cancellation",
)
REPORT_WINDOW_DAYS = 30


def payout_cents(claimed_cents: int, excess_cents: int, limit_cents: int) -> int:
    """Exact payout: claim capped at limit, minus excess, floored."""
    if claimed_cents < 0 or excess_cents < 0 or limit_cents < 0:
        raise ValidationError("claim, excess, and limit must not be negative")
    if limit_cents <= excess_cents:
        raise ValidationError("policy limit must pass the excess")
    return max(0, min(claimed_cents, limit_cents) - excess_cents)


def _validate_policy(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    require_order(starts, ends, "policy")
    if int(values["limit_cents"]) <= int(values["excess_cents"]):
        raise ValidationError("policy limit must pass the excess")


def _validate_claim(store: Store, values: Record) -> None:
    if not creating(values):
        return
    policy = store.get_in("insurance_policies", int(values["policy_id"]), ("active",), "policy")
    occurred = parse_ts(str(values["occurred_at"]))
    reported = parse_ts(str(values["reported_at"]))
    if occurred < parse_ts(str(policy["starts_at"])) or occurred >= parse_ts(
        str(policy["ends_at"])
    ):
        raise ConflictError(
            f"incident occurred outside policy #{policy['id']} window "
            f"{policy['starts_at']} to {policy['ends_at']}"
        )
    if reported < occurred:
        raise ValidationError("reported_at cannot precede occurred_at")
    if reported - occurred > timedelta(days=REPORT_WINDOW_DAYS):
        raise ConflictError(
            f"claim reported {(reported - occurred).days} days after occurring; "
            f"the window is {REPORT_WINDOW_DAYS} days"
        )
    expected = payout_cents(
        int(values["claimed_cents"]),
        int(policy["excess_cents"]),
        int(policy["limit_cents"]),
    )
    if int(values["payout_cents"]) != expected:
        raise ValidationError(f"payout_cents must be the computed {expected}")


def _settled_total(store: Store, claim_id: int) -> int:
    return store.sum_field(
        "claim_settlements", "amount_cents", {"claim_id": claim_id, "status": "recorded"}
    )


def _validate_settlement(store: Store, values: Record) -> None:
    if not creating(values):
        return
    claim = store.get_in(
        "insurance_claims",
        int(values["claim_id"]),
        ("reported", "assessing"),
        "claim",
    )
    if parse_ts(str(values["settled_at"])) < parse_ts(str(claim["reported_at"])):
        raise ValidationError("settled_at cannot precede reported_at")
    already = _settled_total(store, int(values["claim_id"]))
    if already + int(values["amount_cents"]) > int(claim["payout_cents"]):
        raise ConflictError(
            f"settlements would reach {already + int(values['amount_cents'])} cents, "
            f"over the payout {claim['payout_cents']}"
        )


POLICY_SPEC = spec(
    "insurance_policies",
    insurer=text(),
    cover=text(choices=COVERS),
    policy_number=text(max_length=40),
    excess_cents=money(default=0),
    limit_cents=money(),
    premium_cents=money(default=0),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("active", ("active", "lapsed", "cancelled")),
    transitions={"active": ("lapsed", "cancelled")},
    unique=("policy_number",),
    validate=_validate_policy,
)

CLAIM_SPEC = spec(
    "insurance_claims",
    policy_id=ref(),
    incident_ref=text(max_length=60),
    occurred_at=stamp(),
    reported_at=stamp(),
    claimed_cents=money(),
    payout_cents=money(default=0),
    rejection_reason=text(max_length=200, required=False, default=""),
    status=status("reported", ("reported", "assessing", "settled", "rejected", "withdrawn")),
    transitions={
        "reported": ("assessing", "settled", "rejected", "withdrawn"),
        "assessing": ("settled", "rejected", "withdrawn"),
    },
    validate=_validate_claim,
)

SETTLEMENT_SPEC = spec(
    "claim_settlements",
    claim_id=ref(),
    settled_at=stamp(),
    amount_cents=money(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_settlement,
)

SPECS = {s.table: s for s in (POLICY_SPEC, CLAIM_SPEC, SETTLEMENT_SPEC)}
