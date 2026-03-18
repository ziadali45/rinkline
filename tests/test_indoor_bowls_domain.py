"""Indoor bowls: ends, league points, rink fees, coaching (domain half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import indoor_bowls as bowls
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _rink(store: Store, code: str = "RINK-1") -> Record:
    return store.create(
        "bowls_rinks",
        {"code": code, "name": f"Rink {code}", "surface": "carpet", "length_m": 37},
    )


def _team(store: Store, code: str, division: str = "premier") -> Record:
    return store.create(
        "bowls_teams",
        {
            "code": code,
            "name": f"Team {code}",
            "division": division,
            "captain_name": "Captain Cal",
            "captain_email": f"{code.lower()}@example.org",
        },
    )


def _match(store: Store, ends_planned: int = 4) -> Record:
    rink = _rink(store)
    home = _team(store, "HOME")
    away = _team(store, "AWAY")
    return bowls.schedule_match(
        store,
        int(rink["id"]),
        int(home["id"]),
        int(away["id"]),
        "2027-01-16T14:00:00Z",
        "2027-01-16T16:00:00Z",
        ends_planned,
    )


def test_scoring_points_fees_and_weights_exact() -> None:
    assert bowls.end_winner(3, 1) == "home"
    assert bowls.end_winner(0, 2) == "away"
    assert bowls.end_winner(2, 2) == "tied"
    assert bowls.shot_difference(18, 12) == 6
    assert bowls.shot_difference(9, 14) == -5
    assert bowls.match_points(18, 12, 11, 7) == (3, 0)
    assert bowls.match_points(12, 18, 11, 7) == (1, 2)
    assert bowls.match_points(15, 15, 9, 9) == (1, 1)
    assert bowls.match_points(15, 15, 10, 8) == (2, 1)
    assert bowls.handicap_adjusted(12, 3) == 15
    assert bowls.rink_fee_cents(120, "premier") == 4_800
    assert bowls.rink_fee_cents(120, "social") == 1_600
    assert bowls.coaching_fee_cents(60, 4) == 750
    assert bowls.match_minutes("2027-01-16T14:00:00Z", "2027-01-16T16:00:00Z") == 120
    assert bowls.bowl_weight_ok(1_400, "mid") is True
    assert bowls.bowl_weight_ok(900, "mid") is False
    assert bowls.ends_share_bp(11, 18) == 6_111
    assert bowls.grams_from_kg(Decimal("1.4")) == 1_400
    quote = bowls.quote_bowls("premier", 120, 18, 12, 4)
    assert quote["rink_fee_cents"] == 4_800
    assert quote["home_points"] == 3
    assert quote["coaching_fee_cents"] == 1_500
    with pytest.raises(ValidationError, match="home_shots"):
        bowls.end_winner(9, 0)
    with pytest.raises(ValidationError, match="division must be"):
        bowls.rink_fee_cents(60, "elite")
    with pytest.raises(ValidationError, match="bias must be"):
        bowls.bowl_weight_ok(1_400, "banana")


def test_schedule_fee_clashes_and_self_play(store: Store) -> None:
    rink = _rink(store)
    home = _team(store, "HOME")
    away = _team(store, "AWAY")
    third = _team(store, "THIRD", division="first")
    match = bowls.schedule_match(
        store,
        int(rink["id"]),
        int(home["id"]),
        int(away["id"]),
        "2027-01-16T14:00:00Z",
        "2027-01-16T16:00:00Z",
        18,
    )
    assert match["fee_cents"] == 4_800
    assert match["minutes"] == 120
    with pytest.raises(ConflictError, match="rink already hosts"):
        bowls.schedule_match(
            store,
            int(rink["id"]),
            int(third["id"]),
            int(away["id"]),
            "2027-01-16T15:00:00Z",
            "2027-01-16T17:00:00Z",
            18,
        )
    other_rink = _rink(store, code="RINK-2")
    with pytest.raises(ConflictError, match="already plays"):
        bowls.schedule_match(
            store,
            int(other_rink["id"]),
            int(home["id"]),
            int(third["id"]),
            "2027-01-16T15:00:00Z",
            "2027-01-16T17:00:00Z",
            18,
        )
    with pytest.raises(ValidationError, match="play itself"):
        bowls.schedule_match(
            store,
            int(other_rink["id"]),
            int(home["id"]),
            int(home["id"]),
            "2027-01-17T14:00:00Z",
            "2027-01-17T16:00:00Z",
            18,
        )


def test_ends_sequence_finish_and_points(store: Store) -> None:
    match = _match(store, ends_planned=4)
    started = bowls.start_match(store, int(match["id"]))
    assert started["status"] == "in_play"
    first = bowls.record_end(store, int(match["id"]), 3, 1, "2027-01-16T14:20:00Z")
    assert first["winner"] == "home"
    assert first["home_total"] == 3
    assert first["ends_left"] == 3
    bowls.record_end(store, int(match["id"]), 0, 2, "2027-01-16T14:40:00Z")
    bowls.record_end(store, int(match["id"]), 2, 2, "2027-01-16T15:00:00Z")
    with pytest.raises(ConflictError, match="holds 3 of 4"):
        bowls.finish_match(store, int(match["id"]))
    bowls.record_end(store, int(match["id"]), 4, 0, "2027-01-16T15:20:00Z")
    with pytest.raises(ConflictError, match="already holds"):
        bowls.record_end(store, int(match["id"]), 1, 0, "2027-01-16T15:40:00Z")
    finished = bowls.finish_match(store, int(match["id"]))
    assert finished["status"] == "completed"
    assert finished["home_shots"] == 9
    assert finished["away_shots"] == 5
    assert finished["home_ends"] == 2
    assert finished["away_ends"] == 1
    assert finished["home_points"] == 3
    assert finished["away_points"] == 0
    assert finished["shot_difference"] == 4
    position = bowls.match_position(store, int(match["id"]))
    assert position["ends_played"] == 4
    assert position["home_ends_share_bp"] == 5_000


def test_team_position_after_completed_match(store: Store) -> None:
    match = _match(store, ends_planned=2)
    bowls.record_end(store, int(match["id"]), 3, 1, "2027-01-16T14:20:00Z")
    bowls.record_end(store, int(match["id"]), 1, 2, "2027-01-16T14:40:00Z")
    bowls.finish_match(store, int(match["id"]))
    home = store.list("bowls_teams", where={"code": "HOME"})[0]
    away = store.list("bowls_teams", where={"code": "AWAY"})[0]
    home_pos = bowls.team_position(store, int(home["id"]))
    assert home_pos["matches_completed"] == 1
    assert home_pos["wins"] == 1
    assert home_pos["points"] == 2
    assert home_pos["shots_for"] == 4
    assert home_pos["shot_difference"] == 1
    away_pos = bowls.team_position(store, int(away["id"]))
    assert away_pos["wins"] == 0
    assert away_pos["points"] == 0
    assert away_pos["shot_difference"] == -1
