"""Ringette: teams, rings, shot clock, and game records.

Rules unique to this slice:
- Ringette is not hockey with a ring: the shot clock is thirty
  seconds, a pass must cross each blue line to a teammate, and
  the ring itself is a hollow rubber torus of stated weight.
  Rings outside 160-190 grams are refused at inventory, because
  a light ring floats and a heavy one injures.
- A game record carries periods and goals; shot-clock
  violations are separate events per team, counted from the
  events themselves so the summary cannot drift from them. Goal
  difference and points (two for a win, one for a draw) are
  computed, never typed.
- Shot-clock checks measure the display against a stopwatch in
  exact tenths of a second; drift beyond five tenths fails and
  the clock is flagged for the next game until a passing check.
- Team names and fixtures are viewer-safe. Player-level detail
  is not stored here; game records, ring inventory, and the
  summary need a manager, checks and violation events an
  operator.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text

DIVISIONS = ("u12", "u14", "u16", "u19", "open")
SHOT_CLOCK_SECONDS = 30
RING_MIN_GRAMS = 160
RING_MAX_GRAMS = 190
CLOCK_DRIFT_LIMIT_TENTHS = 5
POINTS_WIN = 2
POINTS_DRAW = 1


def ring_weight_ok(weight_grams: int) -> bool:
    """True when a ring is inside the regulation weight band."""
    return RING_MIN_GRAMS <= weight_grams <= RING_MAX_GRAMS


def match_points(goals_for: int, goals_against: int) -> int:
    """League points from a scoreline, exact."""
    if goals_for < 0 or goals_against < 0:
        raise ValidationError("goals cannot be negative")
    if goals_for > goals_against:
        return POINTS_WIN
    return POINTS_DRAW if goals_for == goals_against else 0


def _validate_ring(_store: Store, values: Record) -> None:
    if not ring_weight_ok(int(values["weight_grams"])):
        raise ValidationError(
            f"ring weight {values['weight_grams']} g is outside {RING_MIN_GRAMS}-{RING_MAX_GRAMS} g"
        )


def _validate_game(_store: Store, values: Record) -> None:
    if values["home_team"] == values["away_team"]:
        raise ValidationError("a team cannot play itself")
    if int(values["periods"]) not in (2, 4):
        raise ValidationError("ringette games run two halves or four quarters")


TEAM_SPEC = spec(
    "ringette_teams",
    name=text(max_length=80),
    division=text(choices=DIVISIONS),
    home_colour=text(max_length=40),
    status=status("active", ("active", "withdrawn")),
    unique=("name",),
    transitions={"active": ("withdrawn",), "withdrawn": ("active",)},
)

RING_SPEC = spec(
    "ringette_rings",
    code=text(max_length=20),
    weight_grams=count(minimum=1, maximum=1_000),
    colour=text(max_length=40),
    status=status("in_use", ("in_use", "damaged", "retired")),
    unique=("code",),
    transitions={"in_use": ("damaged", "retired"), "damaged": ("in_use", "retired")},
    validate=_validate_ring,
)

GAME_SPEC = spec(
    "ringette_games",
    home_team=text(max_length=80),
    away_team=text(max_length=80),
    division=text(choices=DIVISIONS),
    played_at=stamp(),
    periods=count(minimum=1, maximum=6, default=4),
    home_goals=count(maximum=100, default=0),
    away_goals=count(maximum=100, default=0),
    status=status("scheduled", ("scheduled", "played", "void")),
    transitions={"scheduled": ("played", "void")},
    validate=_validate_game,
)

VIOLATION_SPEC = spec(
    "shot_clock_violations",
    game_id=ref(),
    team_name=text(max_length=80),
    occurred_at=stamp(),
    period_number=count(minimum=1, maximum=6),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

CLOCK_CHECK_SPEC = spec(
    "shot_clock_checks",
    checked_at=stamp(),
    drift_tenths=count(minimum=-600, maximum=600, default=0),
    checker_name=text(max_length=80),
    passed=flag(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (TEAM_SPEC, RING_SPEC, GAME_SPEC, VIOLATION_SPEC, CLOCK_CHECK_SPEC)}


# -- service layer ---------------------------------------------------
def record_result(
    store: Store, game_id: int, home_goals: int, away_goals: int, played_at: str
) -> Record:
    """Record a result; points and difference derive from goals."""
    parse_ts(played_at, "played_at")
    game = store.get("ringette_games", game_id)
    if game["status"] != "scheduled":
        raise ConflictError(f"game #{game_id} is {game['status']}")
    entry = store.transition(
        "ringette_games",
        game_id,
        "played",
        {"home_goals": home_goals, "away_goals": away_goals, "played_at": played_at},
    )
    entry["home_points"] = match_points(home_goals, away_goals)
    entry["away_points"] = match_points(away_goals, home_goals)
    entry["goal_difference"] = home_goals - away_goals
    return entry


def record_violation(
    store: Store, game_id: int, team_name: str, occurred_at: str, period_number: int
) -> Record:
    """Record a shot-clock violation against a named team."""
    parse_ts(occurred_at, "occurred_at")
    game = store.get("ringette_games", game_id)
    if team_name not in (game["home_team"], game["away_team"]):
        raise ValidationError(f"{team_name!r} is not playing in game #{game_id}")
    entry = store.create(
        "shot_clock_violations",
        {
            "game_id": game_id,
            "team_name": team_name,
            "occurred_at": occurred_at,
            "period_number": period_number,
        },
    )
    entry["team_violations"] = store.count(
        "shot_clock_violations", {"game_id": game_id, "team_name": team_name, "status": "recorded"}
    )
    return entry


def record_clock_check(
    store: Store, checked_at: str, drift_tenths: int, checker_name: str
) -> Record:
    """Check the shot clock against a stopwatch, exact tenths."""
    parse_ts(checked_at, "checked_at")
    passed = abs(drift_tenths) <= CLOCK_DRIFT_LIMIT_TENTHS
    entry = store.create(
        "shot_clock_checks",
        {
            "checked_at": checked_at,
            "drift_tenths": drift_tenths,
            "passed": 1 if passed else 0,
            "checker_name": checker_name,
        },
    )
    entry["shot_clock_seconds"] = SHOT_CLOCK_SECONDS
    return entry


def standings(store: Store, division: str) -> list[Record]:
    """Points table for a division from played games, computed."""
    if division not in DIVISIONS:
        raise ValidationError(f"division must be one of {DIVISIONS}: {division!r}")
    table: dict[str, Record] = {}
    for team in store.list("ringette_teams", where={"division": division, "status": "active"}):
        table[str(team["name"])] = {
            "team": team["name"],
            "played": 0,
            "points": 0,
            "goals_for": 0,
            "goals_against": 0,
        }
    for game in store.list(
        "ringette_games", where={"division": division, "status": "played"}, order="played_at"
    ):
        for name, scored, conceded in (
            (str(game["home_team"]), int(game["home_goals"]), int(game["away_goals"])),
            (str(game["away_team"]), int(game["away_goals"]), int(game["home_goals"])),
        ):
            row = table.setdefault(
                name,
                {"team": name, "played": 0, "points": 0, "goals_for": 0, "goals_against": 0},
            )
            row["played"] += 1
            row["points"] += match_points(scored, conceded)
            row["goals_for"] += scored
            row["goals_against"] += conceded
    rows = list(table.values())
    for row in rows:
        row["goal_difference"] = int(row["goals_for"]) - int(row["goals_against"])
    return sorted(
        rows,
        key=lambda row: (-int(row["points"]), -int(row["goal_difference"]), str(row["team"])),
    )


def ringette_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Games, goals, violations, clock checks, and rings."""
    return {
        "games_played": store.count_between(
            "ringette_games", "played_at", start, end, {"status": "played"}
        ),
        "home_goals": store.sum_between(
            "ringette_games", "home_goals", "played_at", start, end, {"status": "played"}
        ),
        "away_goals": store.sum_between(
            "ringette_games", "away_goals", "played_at", start, end, {"status": "played"}
        ),
        "violations": store.count_between("shot_clock_violations", "occurred_at", start, end),
        "clock_checks": store.count_between("shot_clock_checks", "checked_at", start, end),
        "clock_checks_failed": store.count_between(
            "shot_clock_checks", "checked_at", start, end, {"passed": 0}
        ),
        "rings_in_use": store.count("ringette_rings", {"status": "in_use"}),
        "teams_by_division": store.group_counts(
            "ringette_teams", "division", where={"status": "active"}, choices=DIVISIONS
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    divisions=DIVISIONS,
    shot_clock_seconds=SHOT_CLOCK_SECONDS,
    ring_min_grams=RING_MIN_GRAMS,
    ring_max_grams=RING_MAX_GRAMS,
)
add_team = commands.creator("ringette_teams", ("name", "division", "home_colour"))
list_teams = commands.lister("ringette_teams", order="name", filters=("division", "status"))
add_ring = commands.creator("ringette_rings", ("code", "weight_grams", "colour"))
list_rings = commands.lister("ringette_rings", order="code", filters=("status",))
schedule_game = commands.creator(
    "ringette_games", ("home_team", "away_team", "division", "played_at", "periods")
)
list_games = commands.lister("ringette_games", order="played_at", filters=("division", "status"))
result = commands.delegate(record_result, "id:int", "home_goals:int", "away_goals:int", "played_at")
violation = commands.delegate(
    record_violation, "game_id:int", "team_name", "occurred_at", "period_number:int"
)
clock_check = commands.delegate(
    record_clock_check, "checked_at", "drift_tenths:int=0", "checker_name"
)
table = commands.delegate(standings, "division")
summary = commands.delegate(ringette_summary, "window")

COMMANDS = commands.registry(
    "ringette",
    ("catalogue", "Divisions, shot clock, ring weight.", catalogue),
    ("team-add", "Add a team (manager).", add_team),
    ("teams", "Ringette teams.", list_teams),
    ("standings", "Division standings.", table),
    ("ring-add", "Add a ring (manager).", add_ring),
    ("rings", "Ring inventory (manager).", list_rings),
    ("game-add", "Schedule a game (manager).", schedule_game),
    ("games", "Games (manager).", list_games),
    ("result", "Record a result (manager).", result),
    ("violation", "Record a shot-clock violation.", violation),
    ("clock-check", "Check the shot clock.", clock_check),
    ("summary", "Ringette summary (manager).", summary),
)
