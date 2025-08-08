"""Operations layer for coach_contracts: transactional service functions.

Split from ``coach_contracts_services`` so the spec and pure-rule half reads
separately from the functions that move rows; ``coach_contracts_services``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.coach_contracts_services import (
    CONTRACT_KINDS,
    CONTRACT_STATUSES,
    IMPROVEMENT_FLOOR_BASIS_POINTS,
    buyout_cents,
    guaranteed_pay_cents,
    weekly_rate_cents,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def create_contract(
    store: Store,
    coach_id: int,
    kind: str,
    sessions_per_week: int,
    session_fee_cents: int,
    notice_days: int,
    starts_at: str,
    ends_at: str,
) -> Record:
    """Open a coach contract; the weekly rate is computed."""
    row = store.add(
        "coach_contracts",
        coach_id=coach_id,
        kind=kind,
        sessions_per_week=sessions_per_week,
        session_fee_cents=session_fee_cents,
        weekly_rate_cents=weekly_rate_cents(sessions_per_week, session_fee_cents),
        notice_days=notice_days,
        starts_at=starts_at,
        ends_at=ends_at,
    )
    coach = store.get("coaches", coach_id)
    row["coach_name"] = coach["name"]
    return row


def give_notice(
    store: Store, contract_id: int, given_at: str, given_by: str, reason: str
) -> Record:
    """Give notice; the earliest clean end date is stated."""
    contract = store.get_in("coach_contracts", contract_id, ("active",), "contract")
    given = parse_ts(given_at, "given_at")
    if given < parse_ts(str(contract["starts_at"])):
        raise ValidationError("notice cannot be given before the contract starts")
    with store.transaction():
        row = store.add(
            "contract_notices",
            contract_id=contract_id,
            given_at=given_at,
            given_by=given_by,
            reason=reason,
        )
        store.transition("coach_contracts", contract_id, "notice", {"notice_given_at": given_at})
    row["notice_expires_at"] = format_ts(given + timedelta(days=int(contract["notice_days"])))
    return row


def end_contract(store: Store, contract_id: int, ends_at: str) -> Record:
    """End a contract; unworked notice is bought out exactly."""
    contract = store.get_in("coach_contracts", contract_id, ("active", "notice"), "contract")
    notice_given = contract["notice_given_at"] or ends_at
    owed = buyout_cents(
        int(contract["weekly_rate_cents"]),
        int(contract["notice_days"]),
        str(notice_given),
        ends_at,
    )
    if contract["status"] == "active":
        owed = buyout_cents(
            int(contract["weekly_rate_cents"]),
            int(contract["notice_days"]),
            ends_at,
            ends_at,
        )
    row = store.transition("coach_contracts", contract_id, "ended", {"buyout_cents": owed})
    row["ended_at"] = ends_at
    return row


def record_session_week(
    store: Store, contract_id: int, week_starts_at: str, sessions_delivered: int
) -> Record:
    """Record a week; the guarantee pays even when quiet."""
    contract = store.get("coach_contracts", contract_id)
    pay = guaranteed_pay_cents(
        sessions_delivered,
        int(contract["sessions_per_week"]),
        int(contract["session_fee_cents"]),
    )
    row = store.add(
        "contract_session_weeks",
        contract_id=contract_id,
        week_starts_at=week_starts_at,
        sessions_delivered=sessions_delivered,
        pay_cents=pay,
    )
    row["guarantee_shortfall_sessions"] = max(
        0, int(contract["sessions_per_week"]) - sessions_delivered
    )
    return row


def record_review(
    store: Store,
    contract_id: int,
    reviewed_at: str,
    criterion: str,
    score_basis_points: int,
    reviewer_name: str,
) -> Record:
    """Record a review; under the floor starts an improvement plan."""
    plan = score_basis_points < IMPROVEMENT_FLOOR_BASIS_POINTS
    row = store.add(
        "contract_reviews",
        contract_id=contract_id,
        reviewed_at=reviewed_at,
        criterion=criterion,
        score_basis_points=score_basis_points,
        improvement_plan=1 if plan else 0,
        reviewer_name=reviewer_name,
    )
    if plan:
        row["plan_review_at"] = format_ts(parse_ts(reviewed_at, "reviewed_at") + timedelta(days=42))
    return row


def contract_position(store: Store, contract_id: int) -> Record:
    """Sessions, pay, reviews, and buyout for one contract."""
    contract = store.get("coach_contracts", contract_id)
    coach = store.get("coaches", int(contract["coach_id"]))
    weeks = store.list(
        "contract_session_weeks", where={"contract_id": contract_id, "status": "recorded"}
    )
    reviews = store.list(
        "contract_reviews", where={"contract_id": contract_id, "status": "recorded"}
    )
    delivered = commands.total_cents(weeks, "sessions_delivered")
    guaranteed = len(weeks) * int(contract["sessions_per_week"])
    return {
        "contract_id": contract_id,
        "coach_name": coach["name"],
        "kind": contract["kind"],
        "status": contract["status"],
        "weekly_rate_cents": contract["weekly_rate_cents"],
        "notice_days": contract["notice_days"],
        "weeks_recorded": len(weeks),
        "sessions_delivered": delivered,
        "sessions_guaranteed": guaranteed,
        "guarantee_shortfall_sessions": max(0, guaranteed - delivered),
        "pay_cents": commands.total_cents(weeks, "pay_cents"),
        "reviews": len(reviews),
        "improvement_plans": sum(int(row["improvement_plan"]) for row in reviews),
        "buyout_cents": contract["buyout_cents"],
    }


def contract_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Contracts, session pay, and buyouts over a window."""
    contracts = store.between("coach_contracts", "starts_at", start, end)
    weeks = store.between(
        "contract_session_weeks", "week_starts_at", start, end, where={"status": "recorded"}
    )
    reviews = store.between(
        "contract_reviews", "reviewed_at", start, end, where={"status": "recorded"}
    )
    return {
        "contracts": len(contracts),
        "contracts_by_status": commands.counts_by(contracts, "status", CONTRACT_STATUSES),
        "weekly_rates_cents": commands.total_cents(contracts, "weekly_rate_cents"),
        "buyouts_cents": commands.total_cents(contracts, "buyout_cents"),
        "weeks_recorded": len(weeks),
        "sessions_delivered": commands.total_cents(weeks, "sessions_delivered"),
        "pay_cents": commands.total_cents(weeks, "pay_cents"),
        "reviews": len(reviews),
        "improvement_plans": sum(int(row["improvement_plan"]) for row in reviews),
    }


def quote_buyout(
    sessions_per_week: int,
    session_fee_cents: int,
    notice_days: int,
    notice_given_at: str,
    ends_at: str,
) -> Record:
    """Weekly rate and buyout for stated dates (viewer)."""
    rate = weekly_rate_cents(sessions_per_week, session_fee_cents)
    return {
        "weekly_rate_cents": rate,
        "notice_days": notice_days,
        "buyout_cents": buyout_cents(rate, notice_days, notice_given_at, ends_at),
    }


def expiring_contracts(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Live contracts ending inside a stated horizon.

    A contract that ends inside its own notice period is a
    buyout waiting to happen; the row flags whether notice
    given today would still expire cleanly before the end.
    """
    if within_days < 1:
        raise ValidationError("within_days must be positive")
    horizon = at + timedelta(days=within_days)
    rows: list[Record] = []
    for contract in store.list("coach_contracts", order="ends_at"):
        if contract["status"] not in ("active", "notice"):
            continue
        ends = parse_ts(str(contract["ends_at"]))
        if not at <= ends <= horizon:
            continue
        coach = store.get("coaches", int(contract["coach_id"]))
        notice_expires = at + timedelta(days=int(contract["notice_days"]))
        rows.append(
            {
                "contract_id": contract["id"],
                "coach_name": coach["name"],
                "kind": contract["kind"],
                "status": contract["status"],
                "ends_at": contract["ends_at"],
                "days_left": (ends - at).days,
                "notice_given": contract["notice_given_at"] is not None,
                "clean_notice_still_possible": notice_expires <= ends,
            }
        )
    return rows


def kind_position(store: Store, kind: str) -> Record:
    """Contracts of one kind: rates, pay, and buyout exposure.

    Budgeting the coaching staff by kind shows where the
    guarantee money sits and what ending every contract in
    the group today would cost in buyouts already recorded.
    """
    if kind not in CONTRACT_KINDS:
        raise ValidationError(f"unknown contract kind {kind!r}")
    contracts = store.list("coach_contracts", where={"kind": kind})
    positions = [contract_position(store, int(row["id"])) for row in contracts]
    return {
        "kind": kind,
        "contracts": len(contracts),
        "contracts_by_status": commands.counts_by(contracts, "status", CONTRACT_STATUSES),
        "weekly_rates_cents": commands.total_cents(contracts, "weekly_rate_cents"),
        "sessions_delivered": sum(int(row["sessions_delivered"]) for row in positions),
        "pay_cents": sum(int(row["pay_cents"]) for row in positions),
        "buyouts_cents": commands.total_cents(contracts, "buyout_cents"),
        "improvement_plans": sum(int(row["improvement_plans"]) for row in positions),
    }
