"""Operations layer for grant_applications: transactional service functions.

Split from ``grant_applications_services`` so the spec and pure-rule half reads
separately from the functions that move rows; ``grant_applications_services``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.grant_applications_services import (
    APPLICATION_STATUSES,
    FUNDERS,
    SPEND_CATEGORIES,
    _claimed_for_milestone,
    award_cents,
    clawback_cents,
    match_cents,
    milestone_cap_cents,
)
from rinkline.store import Record, Store


def create_application(
    store: Store,
    project_name: str,
    funder: str,
    contact_email: str,
    eligible_cents: int,
    share_basis_points: int,
    funder_deadline_at: str,
    starts_at: str,
    ends_at: str,
) -> Record:
    """Open a grant application; the award derives from the share."""
    row = store.add(
        "grant_applications",
        project_name=project_name,
        funder=funder,
        contact_email=contact_email,
        eligible_cents=eligible_cents,
        share_basis_points=share_basis_points,
        award_cents=award_cents(eligible_cents, share_basis_points),
        funder_deadline_at=funder_deadline_at,
        starts_at=starts_at,
        ends_at=ends_at,
    )
    row["match_cents"] = match_cents(eligible_cents, share_basis_points)
    return row


def lodge_application(store: Store, application_id: int, lodged_at: str) -> Record:
    """Lodge before the funder deadline, never after it."""
    application = store.get_in("grant_applications", application_id, ("draft",), "application")
    if parse_ts(lodged_at, "lodged_at") > parse_ts(str(application["funder_deadline_at"])):
        raise ConflictError(
            f"funder deadline was {application['funder_deadline_at']}; "
            "a late application is not lodged by wishing"
        )
    return store.transition(
        "grant_applications", application_id, "lodged", {"lodged_at": lodged_at}
    )


def claim_milestone(
    store: Store, milestone_id: int, claimed_at: str, amount_cents: int, operator_name: str
) -> Record:
    """Draw against an evidenced milestone up to its cap."""
    if amount_cents < 1:
        raise ValidationError("amount_cents must be at least 1")
    milestone = store.get("grant_milestones", milestone_id)
    with store.transaction():
        row = store.add(
            "grant_claims",
            milestone_id=milestone_id,
            claimed_at=claimed_at,
            amount_cents=amount_cents,
            operator_name=operator_name,
        )
        application = store.get("grant_applications", int(milestone["application_id"]))
        cap = milestone_cap_cents(
            int(application["award_cents"]), int(milestone["cap_basis_points"])
        )
        drawn = _claimed_for_milestone(store, milestone_id)
        if drawn == cap and milestone["status"] == "evidenced":
            store.transition("grant_milestones", milestone_id, "claimed")
    row["milestone_cap_cents"] = cap
    row["milestone_drawn_cents"] = drawn
    row["milestone_remaining_cents"] = cap - drawn
    return row


def record_spend(
    store: Store,
    application_id: int,
    spent_at: str,
    category: str,
    supplier_name: str,
    amount_cents: int,
) -> Record:
    """Record eligible spend; the running total is stated."""
    if amount_cents < 1:
        raise ValidationError("amount_cents must be at least 1")
    row = store.add(
        "grant_spend",
        application_id=application_id,
        spent_at=spent_at,
        category=category,
        supplier_name=supplier_name,
        amount_cents=amount_cents,
    )
    row["spent_total_cents"] = store.sum_field(
        "grant_spend", "amount_cents", {"application_id": application_id, "status": "recorded"}
    )
    return row


def close_out(store: Store, application_id: int, closed_at: str) -> Record:
    """Close an awarded grant and state the exact clawback."""
    application = store.get_in("grant_applications", application_id, ("awarded",), "application")
    if parse_ts(closed_at, "closed_at") < parse_ts(str(application["starts_at"])):
        raise ValidationError("closed_at cannot precede the grant start")
    position = grant_position(store, application_id)
    store.transition("grant_applications", application_id, "closed")
    position["status"] = "closed"
    position["closed_at"] = closed_at
    return position


def grant_position(store: Store, application_id: int) -> Record:
    """Award, match, drawn, spent, and clawback (manager)."""
    application = store.get("grant_applications", application_id)
    milestones = store.list("grant_milestones", where={"application_id": application_id})
    drawn = sum(_claimed_for_milestone(store, int(row["id"])) for row in milestones)
    spent = store.sum_field(
        "grant_spend", "amount_cents", {"application_id": application_id, "status": "recorded"}
    )
    eligible = int(application["eligible_cents"])
    share = int(application["share_basis_points"])
    return {
        "application_id": application_id,
        "project_name": application["project_name"],
        "funder": application["funder"],
        "status": application["status"],
        "eligible_cents": eligible,
        "award_cents": application["award_cents"],
        "match_cents": match_cents(eligible, share),
        "drawn_cents": drawn,
        "undrawn_cents": int(application["award_cents"]) - drawn,
        "spent_cents": spent,
        "unspent_eligible_cents": max(0, eligible - spent),
        "clawback_cents": clawback_cents(eligible, spent, share, drawn),
        "milestones": len(milestones),
        "milestones_claimed": commands.count_where(milestones, "status", "claimed"),
    }


def grant_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Applications, claims, and spend over a window (manager)."""
    applications = store.between("grant_applications", "starts_at", start, end)
    claims = store.between("grant_claims", "claimed_at", start, end, where={"status": "recorded"})
    spend = store.between("grant_spend", "spent_at", start, end, where={"status": "recorded"})
    return {
        "applications": len(applications),
        "applications_by_status": commands.counts_by(applications, "status", APPLICATION_STATUSES),
        "eligible_cents": commands.total_cents(applications, "eligible_cents"),
        "award_cents": commands.total_cents(applications, "award_cents"),
        "drawn_cents": commands.total_cents(claims, "amount_cents"),
        "spent_cents": commands.total_cents(spend, "amount_cents"),
        "spend_by_category": {
            category: sum(int(row["amount_cents"]) for row in spend if row["category"] == category)
            for category in SPEND_CATEGORIES
        },
    }


def quote_share(eligible_cents: int, share_basis_points: int) -> Record:
    """Award and match for an eligible cost and share (viewer)."""
    return {
        "eligible_cents": eligible_cents,
        "share_basis_points": share_basis_points,
        "award_cents": award_cents(eligible_cents, share_basis_points),
        "match_cents": match_cents(eligible_cents, share_basis_points),
    }


def stale_milestones(store: Store, at: datetime) -> list[Record]:
    """Milestones past their evidence date with money undrawn.

    A milestone the funder already evidenced but nobody claimed
    is cash left in someone else's budget; the undrawn cap is
    stated in exact cents so it can be chased by amount.
    """
    rows: list[Record] = []
    for milestone in store.list("grant_milestones", order="evidence_due_at"):
        if milestone["status"] in ("claimed", "waived"):
            continue
        evidence_due = parse_ts(str(milestone["evidence_due_at"]))
        if at <= evidence_due:
            continue
        application = store.get("grant_applications", int(milestone["application_id"]))
        if application["status"] != "awarded":
            continue
        cap = milestone_cap_cents(
            int(application["award_cents"]), int(milestone["cap_basis_points"])
        )
        drawn = _claimed_for_milestone(store, int(milestone["id"]))
        rows.append(
            {
                "milestone_id": milestone["id"],
                "project_name": application["project_name"],
                "label": milestone["label"],
                "status": milestone["status"],
                "days_stale": (at - evidence_due).days,
                "undrawn_cents": cap - drawn,
            }
        )
    return rows


def funder_position(store: Store, funder: str) -> Record:
    """Every application to one funder, drawn and spent totals.

    Funders ask what their money did across projects, not per
    application; clawback exposure is summed the same way so
    the answer is one number with rows behind it.
    """
    if funder not in FUNDERS:
        raise ValidationError(f"unknown funder {funder!r}")
    applications = store.list("grant_applications", where={"funder": funder})
    positions = [grant_position(store, int(row["id"])) for row in applications]
    return {
        "funder": funder,
        "applications": len(applications),
        "applications_by_status": commands.counts_by(applications, "status", APPLICATION_STATUSES),
        "eligible_cents": commands.total_cents(applications, "eligible_cents"),
        "award_cents": commands.total_cents(applications, "award_cents"),
        "drawn_cents": sum(int(row["drawn_cents"]) for row in positions),
        "spent_cents": sum(int(row["spent_cents"]) for row in positions),
        "clawback_cents": sum(int(row["clawback_cents"]) for row in positions),
    }
