"""Insurance policies, claims, excess, limits, and settlements.

Rules unique to this slice:
- A claim's payout is computed, never typed: the claimed amount
  capped at the policy limit, minus the excess, floored at
  zero. A claim at or under the excess therefore pays nothing
  and says so in exact cents instead of vanishing.
- A claim must have occurred inside the policy window and be
  reported within thirty days of occurring, both checked
  against explicit operator dates inside the creating
  transaction. A lapsed or cancelled policy takes no new
  claims, however recent the incident.
- Settlements accumulate against the payout and may never pass
  it; the settlement that reaches the payout exactly settles
  the claim in the same transaction. Rejection needs a recorded
  reason and an explicit date, so a refused claim is auditable.
- Policies, claims, and settlements move money and name
  incidents: every register and action needs a manager. The
  catalogue and payout quote are viewer-safe and name nobody.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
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


# -- service layer ---------------------------------------------------
def report_claim(
    store: Store,
    policy_id: int,
    incident_ref: str,
    occurred_at: str,
    reported_at: str,
    claimed_cents: int,
) -> Record:
    """Report a claim; the payout derives from excess and limit."""
    occurred = parse_ts(occurred_at, "occurred_at")
    reported = parse_ts(reported_at, "reported_at")
    policy = store.get("insurance_policies", policy_id)
    payout = payout_cents(claimed_cents, int(policy["excess_cents"]), int(policy["limit_cents"]))
    row = store.create(
        "insurance_claims",
        {
            "policy_id": policy_id,
            "incident_ref": incident_ref,
            "occurred_at": occurred_at,
            "reported_at": reported_at,
            "claimed_cents": claimed_cents,
            "payout_cents": payout,
        },
    )
    row["report_lag_days"] = (reported - occurred).days
    row["below_excess"] = payout == 0
    row["cover"] = policy["cover"]
    return row


def settle_claim(store: Store, claim_id: int, settled_at: str, amount_cents: int) -> Record:
    """Settle part or all of a payout; reaching it settles the claim."""
    parse_ts(settled_at, "settled_at")
    if amount_cents < 1:
        raise ValidationError("amount_cents must be at least 1")
    claim = store.get("insurance_claims", claim_id)
    with store.transaction():
        row = store.create(
            "claim_settlements",
            {"claim_id": claim_id, "settled_at": settled_at, "amount_cents": amount_cents},
        )
        total = _settled_total(store, claim_id)
        if total == int(claim["payout_cents"]):
            store.transition("insurance_claims", claim_id, "settled")
    row["settled_total_cents"] = total
    row["outstanding_cents"] = int(claim["payout_cents"]) - total
    row["claim_status"] = store.get("insurance_claims", claim_id)["status"]
    return row


def policy_position(store: Store, policy_id: int) -> Record:
    """Claims, payouts, settlements, and eroded limit (manager)."""
    policy = store.get("insurance_policies", policy_id)
    claims = store.list("insurance_claims", where={"policy_id": policy_id})
    settled = sum(
        _settled_total(store, int(claim["id"])) for claim in claims if claim["status"] != "rejected"
    )
    return {
        "policy_id": policy_id,
        "cover": policy["cover"],
        "status": policy["status"],
        "excess_cents": policy["excess_cents"],
        "limit_cents": policy["limit_cents"],
        "claims": len(claims),
        "open_claims": sum(1 for claim in claims if claim["status"] in ("reported", "assessing")),
        "claimed_cents": commands.total_cents(claims, "claimed_cents"),
        "payout_cents": commands.total_cents(claims, "payout_cents"),
        "settled_cents": settled,
        "limit_remaining_cents": int(policy["limit_cents"]) - settled,
    }


def insurance_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Claims, payouts, and report lag over a window (manager)."""
    claims = store.between("insurance_claims", "reported_at", start, end)
    settlements = store.between(
        "claim_settlements", "settled_at", start, end, where={"status": "recorded"}
    )
    lags = [
        (parse_ts(str(row["reported_at"])) - parse_ts(str(row["occurred_at"]))).days
        for row in claims
    ]
    return {
        "claims": len(claims),
        "by_status": commands.by_status(claims),
        "claimed_cents": commands.total_cents(claims, "claimed_cents"),
        "payout_cents": commands.total_cents(claims, "payout_cents"),
        "settled_cents": commands.total_cents(settlements, "amount_cents"),
        "below_excess": sum(1 for row in claims if int(row["payout_cents"]) == 0),
        "mean_report_lag_days_tenths": sum(lags) * 10 // len(lags) if lags else 0,
        "policies_active": store.count("insurance_policies", {"status": "active"}),
    }


def quote_payout(claimed_cents: int, excess_cents: int, limit_cents: int) -> Record:
    """Payout for a claim, excess, and limit (viewer)."""
    return {
        "claimed_cents": claimed_cents,
        "excess_cents": excess_cents,
        "limit_cents": limit_cents,
        "payout_cents": payout_cents(claimed_cents, excess_cents, limit_cents),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    covers=COVERS,
    report_window_days=REPORT_WINDOW_DAYS,
)
quote = commands.calculator(
    quote_payout, "claimed_cents:int", "excess_cents:int", "limit_cents:int"
)
list_policies = commands.lister(
    "insurance_policies", order="starts_at", filters=("cover", "status")
)
add_policy = commands.creator(
    "insurance_policies",
    (
        "insurer",
        "cover",
        "policy_number",
        "excess_cents",
        "limit_cents",
        "premium_cents",
        "starts_at",
        "ends_at",
    ),
)
lapse = commands.transitioner("insurance_policies", "lapsed")
report = commands.delegate(
    report_claim,
    "policy_id:int",
    "incident_ref",
    "occurred_at:datestr",
    "reported_at:datestr",
    "claimed_cents:int",
)
list_claims = commands.lister(
    "insurance_claims", order="reported_at", filters=("status",), int_filters=("policy_id",)
)
assess = commands.transitioner("insurance_claims", "assessing")
reject = commands.dated_transitioner(
    "insurance_claims", "rejected", extra_keys=("rejection_reason",)
)
settle = commands.delegate(settle_claim, "claim_id:int", "settled_at:datestr", "amount_cents:int")
list_settlements = commands.lister(
    "claim_settlements", order="settled_at", filters=("status",), int_filters=("claim_id",)
)
position = commands.delegate(policy_position, "policy_id:int")
summary = commands.delegate(insurance_summary, "window")

COMMANDS = commands.registry(
    "insurance",
    ("catalogue", "Covers and report window.", catalogue),
    ("quote", "Payout by claim, excess, limit.", quote),
    ("policies", "Policy register (manager).", list_policies),
    ("policy-add", "Add a policy (manager).", add_policy),
    ("lapse", "Lapse a policy (manager).", lapse),
    ("report", "Report a claim (manager).", report),
    ("claims", "Claim register (manager).", list_claims),
    ("assess", "Move a claim to assessing (manager).", assess),
    ("reject", "Reject a claim with reason (manager).", reject),
    ("settle", "Settle part of a payout (manager).", settle),
    ("settlements", "Settlement register (manager).", list_settlements),
    ("position", "Policy claim position (manager).", position),
    ("summary", "Insurance summary over a window (manager).", summary),
)
