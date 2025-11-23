"""Domain layer for tournaments: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

FORFEIT_GOALS = 3
TOURNAMENT_SIZES = (4, 8)
ROUND_NAMES = {4: ("semifinal", "final"), 8: ("quarterfinal", "semifinal", "final")}
# Seed pairings per size, ordered so winners feed the next round in
# slot order and the top two seeds sit in opposite halves.
SEED_PAIRINGS = {
    4: ((1, 4), (2, 3)),
    8: ((1, 8), (4, 5), (2, 7), (3, 6)),
}


def current_players(store: Store, team_id: int) -> list[Record]:
    """Players still on the roster: active or injured, never released."""
    return [
        row
        for row in store.list("team_players", where={"team_id": team_id})
        if row["status"] in ("active", "injured")
    ]


def _validate_tournament(store: Store, values: Record) -> None:
    league = store.get("leagues", int(values["league_id"]))
    if int(values["team_count"]) not in TOURNAMENT_SIZES:
        raise ValidationError(f"team_count must be 4 or 8: {values['team_count']}")
    for other in store.list("tournaments", where={"league_id": league["id"]}):
        if str(other["name"]).lower() == str(values["name"]).lower():
            raise ConflictError(
                f"tournament {values['name']!r} already exists in league {league['name']!r}"
            )


TOURNAMENT_SPEC = Spec(
    table="tournaments",
    fields=(
        ref("league_id"),
        text("name", 120),
        stamp("starts_at"),
        count("team_count", minimum=4, maximum=8),
        status("seeded", ("seeded", "in_progress", "completed", "cancelled")),
        count("champion_team_id", minimum=1, required=False),
    ),
    transitions={
        "seeded": ("in_progress", "cancelled"),
        "in_progress": ("completed", "cancelled"),
    },
    before_create=_validate_tournament,
)


def _validate_bracket_match(store: Store, values: Record) -> None:
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play itself in a bracket")
    tournament = store.get("tournaments", int(values["tournament_id"]))
    for side in ("home_team_id", "away_team_id"):
        team = store.get("teams", int(values[side]))
        if int(team["league_id"]) != int(tournament["league_id"]):
            raise ValidationError(f"team {team['name']!r} is not in this league")


BRACKET_SPEC = Spec(
    table="bracket_matches",
    fields=(
        ref("tournament_id"),
        text("round_name", choices=("quarterfinal", "semifinal", "final")),
        count("slot", minimum=1, maximum=4),
        count("home_team_id", minimum=1),
        count("away_team_id", minimum=1),
        count("home_goals", maximum=50, default=0),
        count("away_goals", maximum=50, default=0),
        count("winner_team_id", minimum=1, required=False),
        status("scheduled", ("scheduled", "played")),
    ),
    transitions={"scheduled": ("played",)},
    before_create=_validate_bracket_match,
)

SPECS = {spec.table: spec for spec in (TOURNAMENT_SPEC, BRACKET_SPEC)}
