"""Service layer for insurance: transactional logic.

Constants, pure rules, validators, and specs live in
``insurance_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.insurance_domain import _settled_total, payout_cents
from rinkline.store import Record, Store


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
