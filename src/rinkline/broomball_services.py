"""Service layer for broomball: specs, pure rules, domain logic.

Split from ``broomball`` so the declarative and transactional
half reads separately from the CLI wiring; ``broomball``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

DIVISIONS = ("youth", "adult", "mixed")
POSITIONS = ("goalie", "defence", "forward")
EQUIPMENT_KINDS = ("broom", "ball", "shoes", "helmet")
FIXTURE_STATUSES = ("scheduled", "played", "cancelled", "forfeited")
MIN_ROSTER = 6
MAX_ROSTER = 20
MIN_FIXTURE_MINUTES = 40
MAX_FIXTURE_MINUTES = 90
MAX_LOAN_DAYS = 14
LATE_FEE_CENTS_PER_DAY = 150
CONDITION_FLOOR_BASIS_POINTS = 6_000
DEPOSIT_CENTS = {"broom": 2_500, "ball": 1_000, "shoes": 3_000, "helmet": 4_000}
# Legal kit, stated once: a broom is a shaft length, a ball is a
# weight, shoes and helmets pass on condition alone.
BROOM_LENGTH_MM = (900, 1_400)
BALL_WEIGHT_GRAMS = (400, 500)


def points_for(goals_for: int, goals_against: int) -> int:
    """League points for one result: three a win, one a draw."""
    if goals_for < 0 or goals_against < 0:
        raise ValidationError("goals must not be negative")
    if goals_for > goals_against:
        return 3
    return 1 if goals_for == goals_against else 0


def equipment_passes(kind: str, size_mm: int, weight_grams: int, condition_bp: int) -> bool:
    """Whether kit is legal to loan: kind bands plus condition floor."""
    if kind not in EQUIPMENT_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(EQUIPMENT_KINDS)}: {kind!r}")
    if not 0 <= condition_bp <= 10_000:
        raise ValidationError("condition_basis_points must be 0-10000")
    if condition_bp < CONDITION_FLOOR_BASIS_POINTS:
        return False
    if kind == "broom":
        return BROOM_LENGTH_MM[0] <= size_mm <= BROOM_LENGTH_MM[1]
    if kind == "ball":
        return BALL_WEIGHT_GRAMS[0] <= weight_grams <= BALL_WEIGHT_GRAMS[1]
    return True


def deposit_for(kind: str) -> int:
    """Exact deposit in cents for one kind of kit."""
    try:
        return DEPOSIT_CENTS[kind]
    except KeyError:
        raise ValidationError(
            f"kind must be one of {', '.join(EQUIPMENT_KINDS)}: {kind!r}"
        ) from None


def late_fee_cents(deposit_cents: int, due_at: str, returned_at: str) -> int:
    """Late fee by whole days past due, capped at the deposit."""
    if deposit_cents < 0:
        raise ValidationError("deposit_cents must not be negative")
    late = parse_ts(returned_at, "returned_at") - parse_ts(due_at, "due_at")
    days = late.days if late > timedelta(0) else 0
    return min(deposit_cents, days * LATE_FEE_CENTS_PER_DAY)


def _team(store: Store, team_id: int) -> Record:
    return store.get_in("broomball_teams", team_id, ("active",), "team")


def _check_team(store: Store, values: Record) -> None:
    matches = store.list_lower("broomball_teams", "name", str(values["name"]))
    for other in matches:
        if other["id"] != values.get("id"):
            raise ConflictError(f"team {values['name']!r} already exists")


def _current_players(store: Store, team_id: int) -> list[Record]:
    return store.list(
        "broomball_players",
        where={"team_id": team_id, "status": ("active", "injured")},
    )


def _check_player(store: Store, values: Record) -> None:
    team = _team(store, int(values["team_id"]))
    if not creating(values):
        return
    roster = _current_players(store, int(team["id"]))
    if len(roster) >= int(team["roster_size"]):
        raise ConflictError(f"team {team['name']!r} roster is full ({team['roster_size']})")
    for other in roster:
        if int(other["jersey_number"]) == int(values["jersey_number"]):
            raise ConflictError(f"jersey {values['jersey_number']} is already worn")
        if str(other["player_name"]).lower() == str(values["player_name"]).lower():
            raise ConflictError(f"{values['player_name']!r} is already registered")


def _check_fixture(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "broomball fixture")
    minutes = int(minutes_between(starts, ends))
    if not MIN_FIXTURE_MINUTES <= minutes <= MAX_FIXTURE_MINUTES:
        raise ValidationError(
            f"a broomball fixture runs {MIN_FIXTURE_MINUTES}-{MAX_FIXTURE_MINUTES} "
            f"minutes: {minutes}"
        )
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play itself")
    if not creating(values):
        return
    _team(store, int(values["home_team_id"]))
    _team(store, int(values["away_team_id"]))
    clash = store.overlapping(
        "broomball_fixtures",
        starts,
        ends,
        where={"sheet_label": values["sheet_label"]},
        skip_statuses=("cancelled", "forfeited"),
    )
    if clash is not None:
        raise ConflictError(
            f"sheet {values['sheet_label']!r} already hosts fixture #{clash['id']} then"
        )


def _check_equipment(_store: Store, values: Record) -> None:
    passes = equipment_passes(
        str(values["kind"]),
        int(values["size_mm"]),
        int(values["weight_grams"]),
        int(values["condition_basis_points"]),
    )
    if values["status"] == "in_service" and not passes:
        raise ValidationError("kit that fails its kind band or condition floor is not in service")


def _check_loan(store: Store, values: Record) -> None:
    equipment = store.get("broomball_equipment", int(values["equipment_id"]))
    if int(values["deposit_cents"]) != deposit_for(str(equipment["kind"])):
        raise ValidationError(
            f"deposit_cents must be the computed {deposit_for(str(equipment['kind']))}"
        )
    loaned = parse_ts(str(values["loaned_at"]), "loaned_at")
    due = parse_ts(str(values["due_at"]), "due_at")
    if due <= loaned or due - loaned > timedelta(days=MAX_LOAN_DAYS):
        raise ValidationError(f"a loan runs at most {MAX_LOAN_DAYS} days from loaned_at")
    if not creating(values):
        return
    if equipment["status"] != "in_service":
        raise ConflictError(f"equipment {equipment['code']!r} is {equipment['status']}")
    live = store.count("broomball_loans", {"equipment_id": equipment["id"], "status": "loaned"})
    if live:
        raise ConflictError(f"equipment {equipment['code']!r} is already on loan")


TEAM_SPEC = spec(
    "broomball_teams",
    name=text(max_length=80),
    captain_name=text(),
    captain_email=email("captain_email"),
    division=text(choices=DIVISIONS),
    roster_size=count(minimum=MIN_ROSTER, maximum=MAX_ROSTER),
    status=status("active", ("active", "withdrawn")),
    transitions={"active": ("withdrawn",)},
    validate=_check_team,
)

PLAYER_SPEC = spec(
    "broomball_players",
    team_id=ref(),
    player_name=text(),
    position=text(choices=POSITIONS),
    jersey_number=count(minimum=1, maximum=99),
    registered_at=stamp(),
    status=status("active", ("active", "injured", "released")),
    transitions={"active": ("injured", "released"), "injured": ("active", "released")},
    validate=_check_player,
)

FIXTURE_SPEC = spec(
    "broomball_fixtures",
    home_team_id=ref(),
    away_team_id=ref(),
    sheet_label=text(max_length=40),
    starts_at=stamp(),
    ends_at=stamp(),
    home_goals=count(maximum=50, default=0),
    away_goals=count(maximum=50, default=0),
    status=status("scheduled", FIXTURE_STATUSES),
    transitions={"scheduled": ("played", "cancelled", "forfeited")},
    validate=_check_fixture,
)

EQUIPMENT_SPEC = spec(
    "broomball_equipment",
    code=text(max_length=40),
    kind=text(choices=EQUIPMENT_KINDS),
    size_mm=count(maximum=3_000),
    weight_grams=count(maximum=10_000),
    condition_basis_points=count(maximum=10_000),
    last_checked_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_equipment,
)

LOAN_SPEC = spec(
    "broomball_loans",
    equipment_id=ref(),
    borrower_name=text(),
    borrower_email=email("borrower_email"),
    loaned_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    deposit_cents=money(),
    refunded_cents=money(default=0),
    status=status("loaned", ("loaned", "returned", "lost")),
    transitions={"loaned": ("returned", "lost")},
    validate=_check_loan,
)

SPECS = specs_of(TEAM_SPEC, PLAYER_SPEC, FIXTURE_SPEC, EQUIPMENT_SPEC, LOAN_SPEC)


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
