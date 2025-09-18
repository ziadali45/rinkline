"""Domain layer for broomball: constants, pure rules, validators, specs.

Split from ``broomball_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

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
