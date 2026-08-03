"""League standings and goal bookkeeping for club slices.

Split from ``store_aggregates`` at the league seam: the generic
bound-parameter aggregates stay there, while the home-and-away
fixture arithmetic every league slice shares lives here. A table
is assembled from one grouped query per axis (played, league
points, score for, score against, home and away) instead of
eight aggregates per team, so the query count is fixed however
many teams are ranked; the rows, order, and seeded zeroes for
teams with no finished fixture are exactly the per-team sums.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from rinkline.errors import ConflictError
from rinkline.store_fields import Record
from rinkline.store_spec import finish_fixture, require_limit

if TYPE_CHECKING:
    from rinkline.store import Store

TotalsOf = Callable[["Store", Record], dict[str, int]]


def finished_team_totals(
    store: Store, table: str, team_id: int, home_field: str, away_field: str
) -> dict[str, int]:
    """Played, league points, and score for/against, summed in SQL.

    Home-and-away league slices spelled the same eight bound
    aggregates over finished fixtures; the sums live here once,
    with the slice naming its score columns (goals or points).
    One team is eight aggregates; a whole table uses the grouped
    axes in :func:`league_table_rows` instead.
    """
    finished = {"status": "finished"}
    return {
        "played": store.count(table, {"home_team_id": team_id, **finished})
        + store.count(table, {"away_team_id": team_id, **finished}),
        "league_points": store.sum_field(
            table, "home_league_points", {"home_team_id": team_id, **finished}
        )
        + store.sum_field(table, "away_league_points", {"away_team_id": team_id, **finished}),
        "points_for": store.sum_field(table, home_field, {"home_team_id": team_id, **finished})
        + store.sum_field(table, away_field, {"away_team_id": team_id, **finished}),
        "points_against": store.sum_field(table, away_field, {"home_team_id": team_id, **finished})
        + store.sum_field(table, home_field, {"away_team_id": team_id, **finished}),
    }


def goal_totals(store: Store, table: str, match: Record) -> dict[str, int]:
    """Goals per side, counted from recorded goals in SQL."""
    return {
        "home_goals": store.count(
            table,
            {
                "match_id": int(match["id"]),
                "team_id": int(match["home_team_id"]),
                "status": "recorded",
            },
        ),
        "away_goals": store.count(
            table,
            {
                "match_id": int(match["id"]),
                "team_id": int(match["away_team_id"]),
                "status": "recorded",
            },
        ),
    }


def finished_axes(
    store: Store,
    match_table: str,
    choices: tuple[str, ...],
    home_field: str,
    away_field: str,
) -> dict[str, dict[str, int]]:
    """Every standings axis grouped by team, one query per axis.

    ``choices`` seeds each active team at zero on every axis, so
    a team with no finished fixture ranks with zeroes rather
    than vanishing; finished fixtures against inactive teams
    still count for the active side, exactly as the per-team
    aggregates counted them.
    """
    finished = {"status": "finished"}
    axes: dict[str, dict[str, int]] = {
        f"played_{side}": store.group_counts(
            match_table, f"{side}_team_id", where=finished, choices=choices
        )
        for side in ("home", "away")
    }
    for label, group_field, sum_field in (
        ("league_home", "home_team_id", "home_league_points"),
        ("league_away", "away_team_id", "away_league_points"),
        ("for_home", "home_team_id", home_field),
        ("for_away", "away_team_id", away_field),
        ("against_home", "home_team_id", away_field),
        ("against_away", "away_team_id", home_field),
    ):
        axes[label] = store.group_totals(
            match_table, group_field, sum_field, choices=choices, where=finished
        )
    return axes


def league_table_rows(
    store: Store,
    team_table: str,
    match_table: str,
    home_field: str,
    away_field: str,
    limit: int,
    limit_max: int,
    for_key: str,
    against_key: str,
    difference_key: str,
) -> list[Record]:
    """Standings by league points, then score difference.

    Only active teams are ranked, bounded by ``limit``; each
    team's totals come from the grouped finished-fixture axes,
    assembled in Python, and the sort is the table's own stated
    order. The slice names its score keys (goals or points) and
    its limit ceiling.
    """
    require_limit(limit, limit_max)
    teams = store.list(team_table, where={"status": "active"}, order="code")
    choices = tuple(str(int(team["id"])) for team in teams)
    axes = finished_axes(store, match_table, choices, home_field, away_field)
    rows: list[Record] = []
    for team in teams:
        key = str(int(team["id"]))
        points_for = axes["for_home"][key] + axes["for_away"][key]
        points_against = axes["against_home"][key] + axes["against_away"][key]
        rows.append(
            {
                "code": team["code"],
                "played": axes["played_home"][key] + axes["played_away"][key],
                "league_points": axes["league_home"][key] + axes["league_away"][key],
                for_key: points_for,
                against_key: points_against,
                difference_key: points_for - points_against,
            }
        )
    rows.sort(
        key=lambda row: (
            -int(row["league_points"]),
            -int(row[difference_key]),
            -int(row[for_key]),
            str(row["code"]),
        )
    )
    return rows[:limit]


def goal_team_totals(store: Store, match_table: str, team_id: int) -> dict[str, int]:
    """League points and goals for one team, summed in SQL."""
    totals = finished_team_totals(store, match_table, team_id, "home_goals", "away_goals")
    return {
        "played": totals["played"],
        "league_points": totals["league_points"],
        "goals_for": totals["points_for"],
        "goals_against": totals["points_against"],
    }


def goal_league_table(store: Store, prefix: str, limit: int, limit_max: int) -> list[Record]:
    """Goal-difference standings for a club slice, bounded."""
    return league_table_rows(
        store,
        f"{prefix}_teams",
        f"{prefix}_matches",
        "home_goals",
        "away_goals",
        limit,
        limit_max,
        "goals_for",
        "goals_against",
        "goal_difference",
    )


def bump_register(store: Store, prefix: str, player_id: int, field: str, delta: int) -> None:
    """Move one player's register by ``delta``, in transaction."""
    player = store.get(f"{prefix}_players", player_id)
    store.patch(f"{prefix}_players", player_id, **{field: int(player[field]) + delta})


def _bump_goals(store: Store, prefix: str, player_id: int, delta: int) -> None:
    bump_register(store, prefix, player_id, "goals", delta)


def record_goal_row(
    store: Store,
    prefix: str,
    match_id: int,
    scorer_id: int,
    values: dict[str, Any],
    totals_of: TotalsOf | None = None,
    on_record: Callable[[], None] | None = None,
) -> Record:
    """Record one goal on a playing match and restate the score.

    The slice supplies its own goal columns (kind, quarter or
    half, centre pass, assist) as ``values``; the playing check,
    the SQL recount, the match patch, and the scorer's register
    are the shared shape. ``totals_of`` overrides the goal count
    for points-weighted slices, and ``on_record`` moves any
    second register (an assister) inside the same transaction.
    """
    with store.transaction():
        match = store.get(f"{prefix}_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        row = store.add(f"{prefix}_goals", match_id=match_id, **values)
        totals = (
            totals_of(store, match) if totals_of else goal_totals(store, f"{prefix}_goals", match)
        )
        store.patch(f"{prefix}_matches", match_id, **totals)
        _bump_goals(store, prefix, scorer_id, 1)
        if on_record is not None:
            on_record()
    row.update(totals)
    return row


def void_latest_goal(
    store: Store,
    prefix: str,
    goal_id: int,
    scorer_field: str,
    totals_of: TotalsOf | None = None,
    on_void: Callable[[Record], None] | None = None,
) -> Record:
    """Void the latest recorded goal and restate the score.

    Only the last goal may be taken back, so the scoresheet
    sequence never needs rewriting; totals are re-counted in
    SQL and the scorer's register drops in the same write.
    ``on_void`` receives the voided row to unwind any second
    register (an assister) in the same transaction.
    """
    with store.transaction():
        goal = store.get(f"{prefix}_goals", goal_id)
        if goal["status"] != "recorded":
            raise ConflictError(f"goal #{goal_id} is {goal['status']}")
        match = store.get(f"{prefix}_matches", int(goal["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            f"{prefix}_goals",
            where={"match_id": int(goal["match_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != goal_id:
            raise ConflictError("only the latest goal may be voided")
        row = store.transition(f"{prefix}_goals", goal_id, "void")
        totals = (
            totals_of(store, match) if totals_of else goal_totals(store, f"{prefix}_goals", match)
        )
        store.patch(f"{prefix}_matches", int(match["id"]), **totals)
        _bump_goals(store, prefix, int(goal[scorer_field]), -1)
        if on_void is not None:
            on_void(goal)
    row.update(totals)
    return row


def goal_finisher(
    prefix: str,
    league_points: Callable[[int, int], int],
    totals_of: TotalsOf | None = None,
    home_key: str = "home_goals",
    away_key: str = "away_goals",
) -> Callable[..., Record]:
    """A ``finish_match`` service settling league points."""

    def finish_match(store: Store, match_id: int) -> Record:
        """Full time: settle league points from the recorded score."""
        totals = totals_of or (lambda s, m: goal_totals(s, f"{prefix}_goals", m))
        return finish_fixture(
            store, f"{prefix}_matches", match_id, totals, league_points, home_key, away_key
        )

    return finish_match


def goal_voider(
    prefix: str,
    scorer_field: str,
    totals_of: TotalsOf | None = None,
    on_void: Callable[[Record], None] | None = None,
) -> Callable[..., Record]:
    """A ``void_goal`` service taking back the latest goal."""

    def void_goal(store: Store, goal_id: int) -> Record:
        """Void the latest recorded goal and restate the score."""
        return void_latest_goal(store, prefix, goal_id, scorer_field, totals_of, on_void)

    return void_goal
