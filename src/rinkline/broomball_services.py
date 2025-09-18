"""Service layer for broomball: transactional domain logic.

Constants, pure rules, validators, and specs live in
``broomball_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.broomball_domain import BALL_WEIGHT_GRAMS as BALL_WEIGHT_GRAMS
from rinkline.broomball_domain import BROOM_LENGTH_MM as BROOM_LENGTH_MM
from rinkline.broomball_domain import CONDITION_FLOOR_BASIS_POINTS as CONDITION_FLOOR_BASIS_POINTS
from rinkline.broomball_domain import DEPOSIT_CENTS as DEPOSIT_CENTS
from rinkline.broomball_domain import DIVISIONS as DIVISIONS
from rinkline.broomball_domain import EQUIPMENT_KINDS as EQUIPMENT_KINDS
from rinkline.broomball_domain import EQUIPMENT_SPEC as EQUIPMENT_SPEC
from rinkline.broomball_domain import FIXTURE_SPEC as FIXTURE_SPEC
from rinkline.broomball_domain import FIXTURE_STATUSES as FIXTURE_STATUSES
from rinkline.broomball_domain import LATE_FEE_CENTS_PER_DAY as LATE_FEE_CENTS_PER_DAY
from rinkline.broomball_domain import LOAN_SPEC as LOAN_SPEC
from rinkline.broomball_domain import MAX_FIXTURE_MINUTES as MAX_FIXTURE_MINUTES
from rinkline.broomball_domain import MAX_LOAN_DAYS as MAX_LOAN_DAYS
from rinkline.broomball_domain import MAX_ROSTER as MAX_ROSTER
from rinkline.broomball_domain import MIN_FIXTURE_MINUTES as MIN_FIXTURE_MINUTES
from rinkline.broomball_domain import MIN_ROSTER as MIN_ROSTER
from rinkline.broomball_domain import PLAYER_SPEC as PLAYER_SPEC
from rinkline.broomball_domain import POSITIONS as POSITIONS
from rinkline.broomball_domain import SPECS as SPECS
from rinkline.broomball_domain import TEAM_SPEC as TEAM_SPEC
from rinkline.broomball_domain import _current_players
from rinkline.broomball_domain import deposit_for as deposit_for
from rinkline.broomball_domain import equipment_passes as equipment_passes
from rinkline.broomball_domain import late_fee_cents as late_fee_cents
from rinkline.broomball_domain import points_for as points_for
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store
from rinkline.units import grams_from_kg as grams_from_kg


def record_result(
    store: Store, fixture_id: int, home_goals: int, away_goals: int, played_at: str
) -> Record:
    """Record a played fixture; points derive from the score."""
    fixture = store.get_in("broomball_fixtures", fixture_id, ("scheduled",), "fixture")
    if parse_ts(played_at, "played_at") < parse_ts(str(fixture["starts_at"])):
        raise ValidationError("a result cannot be recorded before the fixture starts")
    row = store.transition(
        "broomball_fixtures",
        fixture_id,
        "played",
        {"home_goals": home_goals, "away_goals": away_goals},
    )
    row["home_points"] = points_for(home_goals, away_goals)
    row["away_points"] = points_for(away_goals, home_goals)
    return row


def loan_equipment(
    store: Store,
    equipment_id: int,
    borrower_name: str,
    borrower_email: str,
    loaned_at: str,
    due_at: str,
) -> Record:
    """Loan kit against its exact computed deposit."""
    equipment = store.get("broomball_equipment", equipment_id)
    return store.add(
        "broomball_loans",
        equipment_id=equipment_id,
        borrower_name=borrower_name,
        borrower_email=borrower_email,
        loaned_at=loaned_at,
        due_at=due_at,
        deposit_cents=deposit_for(str(equipment["kind"])),
    )


def return_equipment(store: Store, loan_id: int, returned_at: str) -> Record:
    """Return kit; the late fee comes out of the deposit, exact cents."""
    loan = store.get_in("broomball_loans", loan_id, ("loaned",), "loan")
    if parse_ts(returned_at, "returned_at") < parse_ts(str(loan["loaned_at"])):
        raise ValidationError("returned_at cannot precede the loan")
    fee = late_fee_cents(int(loan["deposit_cents"]), str(loan["due_at"]), returned_at)
    row = store.transition(
        "broomball_loans",
        loan_id,
        "returned",
        {"returned_at": returned_at, "refunded_cents": int(loan["deposit_cents"]) - fee},
    )
    row["late_fee_cents"] = fee
    return row


def mark_lost(store: Store, loan_id: int, at: str) -> Record:
    """Mark kit lost at an explicit date; the deposit is kept whole."""
    loan = store.get_in("broomball_loans", loan_id, ("loaned",), "loan")
    parse_ts(at, "at")
    row = store.transition("broomball_loans", loan_id, "lost", {"returned_at": at})
    row["kept_cents"] = int(loan["deposit_cents"])
    return row


def overdue_loans(store: Store, at: datetime) -> list[Record]:
    """Loans past due at an explicit date, earliest first, in SQL."""
    from rinkline.dates import format_ts

    rows = store.list_compared(
        "broomball_loans", "due_at", "<", format_ts(at), where={"status": "loaned"}, order="due_at"
    )
    for row in rows:
        row["days_overdue"] = (at - parse_ts(str(row["due_at"]))).days
    return rows


def team_position(store: Store, team_id: int) -> Record:
    """Played, won, drawn, lost, points, and goals for one team."""
    team = store.get("broomball_teams", team_id)
    played = store.list(
        "broomball_fixtures", where={"home_team_id": team_id, "status": "played"}
    ) + store.list("broomball_fixtures", where={"away_team_id": team_id, "status": "played"})
    won = drawn = lost = goals_for = goals_against = points = 0
    for fixture in played:
        home = int(fixture["home_team_id"]) == team_id
        scored = int(fixture["home_goals"] if home else fixture["away_goals"])
        conceded = int(fixture["away_goals"] if home else fixture["home_goals"])
        goals_for += scored
        goals_against += conceded
        points += points_for(scored, conceded)
        won += scored > conceded
        drawn += scored == conceded
        lost += scored < conceded
    return {
        "team_id": team_id,
        "team": team["name"],
        "division": team["division"],
        "played": len(played),
        "won": won,
        "drawn": drawn,
        "lost": lost,
        "points": points,
        "goals_for": goals_for,
        "goals_against": goals_against,
        "goal_difference": goals_for - goals_against,
        "players": len(_current_players(store, team_id)),
        "fixtures_scheduled": store.count(
            "broomball_fixtures", {"home_team_id": team_id, "status": "scheduled"}
        )
        + store.count("broomball_fixtures", {"away_team_id": team_id, "status": "scheduled"}),
    }


def broomball_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Fixtures, goals, loans, and deposit money over a window."""
    window = store.window(start, end)
    return {
        "fixtures": window.count("broomball_fixtures", "starts_at"),
        "fixtures_by_status": window.groups(
            "broomball_fixtures", "status", FIXTURE_STATUSES, "starts_at"
        ),
        "goals": window.total("broomball_fixtures", "home_goals", "starts_at", status="played")
        + window.total("broomball_fixtures", "away_goals", "starts_at", status="played"),
        "loans": window.count("broomball_loans", "loaned_at"),
        "deposits_cents": window.total("broomball_loans", "deposit_cents", "loaned_at"),
        "refunded_cents": window.total("broomball_loans", "refunded_cents", "loaned_at"),
        "loans_live": store.count("broomball_loans", {"status": "loaned"}),
        "equipment_by_kind": store.group_counts(
            "broomball_equipment", "kind", choices=EQUIPMENT_KINDS
        ),
    }


def quote_loan(kind: str, days_late: int) -> Record:
    """Deposit and late fee for one kind of kit (viewer-safe)."""
    if days_late < 0:
        raise ValidationError("days_late must not be negative")
    deposit = deposit_for(kind)
    fee = min(deposit, days_late * LATE_FEE_CENTS_PER_DAY)
    return {
        "kind": kind,
        "deposit_cents": deposit,
        "late_fee_cents": fee,
        "refunded_cents": deposit - fee,
        "max_loan_days": MAX_LOAN_DAYS,
    }
