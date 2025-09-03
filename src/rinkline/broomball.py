"""Broomball: teams, fixtures, and loaned kit on the ice.

Rules unique to this slice:
- Broomball is played in shoes, not skates: kit legality is a
  broom shaft length, a ball weight in whole grams, and a
  condition floor in basis points, checked before kit can sit
  in service or go out on loan.
- A fixture runs 40-90 minutes on one named sheet, one fixture
  per sheet at a time, and points are three for a win and one
  for a draw, derived from the recorded score.
- Kit loans run at most fourteen days against an exact deposit
  by kind; late returns pay a per-day fee out of the deposit,
  capped at it, and lost kit keeps the deposit whole.
- Captain and borrower names and deposit money are sensitive:
  registers, positions, and the summary need a manager. Results
  and kit returns are operator work; catalogue and quote name
  nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.broomball_services import (
    BALL_WEIGHT_GRAMS,
    BROOM_LENGTH_MM,
    CONDITION_FLOOR_BASIS_POINTS,
    DIVISIONS,
    EQUIPMENT_KINDS,
    EQUIPMENT_SPEC,
    FIXTURE_SPEC,
    FIXTURE_STATUSES,
    LOAN_SPEC,
    MAX_FIXTURE_MINUTES,
    MAX_LOAN_DAYS,
    MIN_FIXTURE_MINUTES,
    PLAYER_SPEC,
    POSITIONS,
    SPECS,
    TEAM_SPEC,
    broomball_summary,
    deposit_for,
    equipment_passes,
    grams_from_kg,
    late_fee_cents,
    loan_equipment,
    mark_lost,
    overdue_loans,
    points_for,
    quote_loan,
    record_result,
    return_equipment,
    team_position,
)

__all__ = (
    "BALL_WEIGHT_GRAMS",
    "BROOM_LENGTH_MM",
    "COMMANDS",
    "CONDITION_FLOOR_BASIS_POINTS",
    "DIVISIONS",
    "EQUIPMENT_KINDS",
    "EQUIPMENT_SPEC",
    "FIXTURE_SPEC",
    "FIXTURE_STATUSES",
    "LOAN_SPEC",
    "MAX_FIXTURE_MINUTES",
    "MAX_LOAN_DAYS",
    "MIN_FIXTURE_MINUTES",
    "PLAYER_SPEC",
    "POSITIONS",
    "SPECS",
    "TEAM_SPEC",
    "broomball_summary",
    "catalogue",
    "deposit_for",
    "equipment",
    "equipment_add",
    "equipment_passes",
    "fixture_add",
    "fixture_cancel",
    "fixtures",
    "grams_from_kg",
    "late_fee_cents",
    "loan",
    "loan_equipment",
    "loans",
    "lost",
    "mark_lost",
    "overdue",
    "overdue_loans",
    "player_add",
    "players",
    "points_for",
    "position",
    "quote",
    "quote_loan",
    "record_result",
    "result",
    "return_equipment",
    "return_kit",
    "summary",
    "team_add",
    "team_position",
    "teams",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    divisions=DIVISIONS,
    positions=POSITIONS,
    equipment_kinds=EQUIPMENT_KINDS,
    max_loan_days=MAX_LOAN_DAYS,
)
quote = commands.calculator(quote_loan, "kind", "days_late:int")
teams = commands.lister("broomball_teams", order="name", filters=("division", "status"))
team_add = commands.creator(
    "broomball_teams", ("name", "captain_name", "captain_email", "division", "roster_size")
)
players = commands.lister(
    "broomball_players", order="jersey_number", filters=("status",), int_filters=("team_id",)
)
player_add = commands.creator(
    "broomball_players", ("team_id", "player_name", "position", "jersey_number", "registered_at")
)
fixtures = commands.lister("broomball_fixtures", order="starts_at", filters=("status",))
fixture_add = commands.creator(
    "broomball_fixtures", ("home_team_id", "away_team_id", "sheet_label", "starts_at", "ends_at")
)
result = commands.delegate(
    record_result, "id:int", "home_goals:int", "away_goals:int", "played_at:datestr"
)
fixture_cancel = commands.transitioner("broomball_fixtures", "cancelled")
equipment = commands.lister("broomball_equipment", order="code", filters=("kind", "status"))
equipment_add = commands.creator(
    "broomball_equipment",
    ("code", "kind", "size_mm", "weight_grams", "condition_basis_points", "last_checked_at"),
)
loan = commands.delegate(
    loan_equipment,
    "equipment_id:int",
    "borrower_name",
    "borrower_email",
    "loaned_at:datestr",
    "due_at:datestr",
)
loans = commands.lister(
    "broomball_loans", order="due_at", filters=("status",), int_filters=("equipment_id",)
)
return_kit = commands.delegate(return_equipment, "id:int", "returned_at:datestr")
lost = commands.delegate(mark_lost, "id:int", "at:datestr")
overdue = commands.delegate(overdue_loans, "at:date")
position = commands.delegate(team_position, "team_id:int")
summary = commands.delegate(broomball_summary, "window")

COMMANDS = commands.registry(
    "broomball",
    ("catalogue", "Divisions, positions, kit kinds.", catalogue),
    ("quote", "Deposit and late fee by kit kind.", quote),
    ("teams", "Team register (manager).", teams),
    ("team-add", "Register a broomball team (manager).", team_add),
    ("players", "Player register (manager).", players),
    ("player-add", "Register a player (manager).", player_add),
    ("fixtures", "Fixture register (manager).", fixtures),
    ("fixture-add", "Schedule a fixture (manager).", fixture_add),
    ("result", "Record a fixture result.", result),
    ("fixture-cancel", "Cancel a fixture (manager).", fixture_cancel),
    ("equipment", "Kit register (manager).", equipment),
    ("equipment-add", "Add checked kit (manager).", equipment_add),
    ("loan", "Loan kit against its deposit (manager).", loan),
    ("loans", "Loan register (manager).", loans),
    ("return", "Return loaned kit.", return_kit),
    ("lost", "Mark kit lost, deposit kept (manager).", lost),
    ("overdue", "Loans past due (manager).", overdue),
    ("position", "One team's points and goals (manager).", position),
    ("summary", "Broomball summary over a window (manager).", summary),
)
