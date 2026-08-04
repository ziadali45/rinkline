"""Grouped aggregates keep the per-row answers, exactly.

The league table, matches-by-surface, staffing cover, camera
coverage, and purge list used to loop per team, per venue, or
over whole tables in Python. These tests pin the grouped SQL
answers against hand-computed values, including the empty and
boundary cases the loops handled by seeding zeroes.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import handball_club as han
from rinkline import security, sessions
from rinkline.commands import Context
from rinkline.errors import ValidationError
from rinkline.sessions_services import roster_staff, staffing_check
from rinkline.store import Record, Store
from rinkline.store_spec import require_choice

Ctx = Callable[[str], Context]
START = "2027-01-16T15:00:00Z"


def _team(store: Store, code: str) -> Record:
    return han.add_team(store, code, f"{code} club", f"Captain {code}")


def _player(store: Store, code: str, team: Record, position: str) -> Record:
    return han.add_player(
        store, code, f"Player {code}", f"{code.lower()}@example.org", int(team["id"]), position
    )


def test_league_table_empty_and_no_matches(store: Store) -> None:
    assert han.league_table(store, 10) == []
    _team(store, "BBB")
    _team(store, "AAA")
    assert han.league_table(store, 10) == [
        {
            "code": "AAA",
            "played": 0,
            "league_points": 0,
            "goals_for": 0,
            "goals_against": 0,
            "goal_difference": 0,
        },
        {
            "code": "BBB",
            "played": 0,
            "league_points": 0,
            "goals_for": 0,
            "goals_against": 0,
            "goal_difference": 0,
        },
    ]
    assert han.league_table(store, 1)[0]["code"] == "AAA"
    with pytest.raises(ValidationError, match="limit runs 1-40"):
        han.league_table(store, 41)


def test_league_table_grouped_axes_hand_checked(store: Store) -> None:
    court = han.add_court(store, "CRT-1", "Main court", "wood")
    home, away, idle = _team(store, "HOM"), _team(store, "AWY"), _team(store, "NEW")
    home_player = _player(store, "PLR-1", home, "left_back")
    away_player = _player(store, "PLR-2", away, "pivot")
    match = han.schedule_match(
        store, int(court["id"]), int(home["id"]), START, int(away["id"]), "member"
    )
    han.start_match(store, int(match["id"]))
    # Home wins 2-1: two league points against none (handball).
    han.record_goal(
        store,
        int(match["id"]),
        int(home["id"]),
        int(home_player["id"]),
        5,
        "open_play",
        "2027-01-16T15:05:00Z",
    )
    han.record_goal(
        store,
        int(match["id"]),
        int(away["id"]),
        int(away_player["id"]),
        12,
        "fast_break",
        "2027-01-16T15:12:00Z",
    )
    han.record_goal(
        store,
        int(match["id"]),
        int(home["id"]),
        int(home_player["id"]),
        20,
        "open_play",
        "2027-01-16T15:20:00Z",
    )
    han.finish_match(store, int(match["id"]))
    # A scheduled fixture against the idle team counts for nobody.
    han.schedule_match(
        store, int(court["id"]), int(home["id"]), "2027-01-23T15:00:00Z", int(idle["id"]), "member"
    )
    assert han.league_table(store, 10) == [
        {
            "code": "HOM",
            "played": 1,
            "league_points": 2,
            "goals_for": 2,
            "goals_against": 1,
            "goal_difference": 1,
        },
        {
            "code": "NEW",
            "played": 0,
            "league_points": 0,
            "goals_for": 0,
            "goals_against": 0,
            "goal_difference": 0,
        },
        {
            "code": "AWY",
            "played": 1,
            "league_points": 0,
            "goals_for": 1,
            "goals_against": 2,
            "goal_difference": -1,
        },
    ]


def test_matches_by_surface_empty_venue_only_and_played(store: Store) -> None:
    assert han.matches_by_surface(store) == {"by_surface": {"wood": 0, "synthetic": 0, "resin": 0}}
    court = han.add_court(store, "CRT-1", "Main court", "wood")
    han.add_court(store, "CRT-2", "Side court", "resin")
    assert han.matches_by_surface(store)["by_surface"] == {
        "wood": 0,
        "synthetic": 0,
        "resin": 0,
    }
    home, away = _team(store, "HOM"), _team(store, "AWY")
    han.schedule_match(store, int(court["id"]), int(home["id"]), START, int(away["id"]), "member")
    han.schedule_match(
        store, int(court["id"]), int(away["id"]), "2027-01-23T15:00:00Z", int(home["id"]), "guest"
    )
    assert han.matches_by_surface(store)["by_surface"] == {
        "wood": 2,
        "synthetic": 0,
        "resin": 0,
    }


def _session(ctx_factory: Ctx, sheet: Record, capacity: str = "150") -> Record:
    return sessions.add_session(
        ctx_factory("manager"),
        {
            "sheet_id": str(sheet["id"]),
            "title": "Public skate",
            "starts_at": "2027-02-01T18:00:00Z",
            "ends_at": "2027-02-01T20:00:00Z",
            "base_price_cents": "1200",
            "capacity": capacity,
        },
    )


def _confirm(store: Store, row: Record) -> None:
    store.transition("session_staffing", int(row["id"]), "confirmed")


def test_staffing_check_cover_boundaries(ctx_factory: Ctx, sheet: Record, store: Store) -> None:
    session = _session(ctx_factory, sheet)
    session_id = int(session["id"])
    # Nobody rostered: capacity 150 needs ceil(150/75)=2 marshals
    # and one first aider (capacity over 100).
    empty = staffing_check(store, session_id)
    assert empty["marshals_required"] == 2
    assert empty["marshals_confirmed"] == 0
    assert empty["marshal_shortfall"] == 2
    assert empty["first_aid_required"] == 1
    assert empty["safely_staffed"] is False
    # Exact-boundary cover counts; late starts and early ends do not.
    _confirm(
        store,
        roster_staff(
            store, session_id, "Mia", "marshal", "2027-02-01T18:00:00Z", "2027-02-01T20:00:00Z"
        ),
    )
    _confirm(
        store,
        roster_staff(
            store, session_id, "Max", "marshal", "2027-02-01T17:00:00Z", "2027-02-01T21:00:00Z"
        ),
    )
    _confirm(
        store,
        roster_staff(
            store, session_id, "Late", "marshal", "2027-02-01T18:01:00Z", "2027-02-01T21:00:00Z"
        ),
    )
    _confirm(
        store,
        roster_staff(
            store, session_id, "Early", "first_aid", "2027-02-01T17:00:00Z", "2027-02-01T19:59:00Z"
        ),
    )
    _confirm(
        store,
        roster_staff(
            store, session_id, "Fay", "first_aid", "2027-02-01T18:00:00Z", "2027-02-01T20:00:00Z"
        ),
    )
    # A merely rostered (unconfirmed) marshal never counts.
    roster_staff(
        store, session_id, "Rob", "marshal", "2027-02-01T17:00:00Z", "2027-02-01T21:00:00Z"
    )
    check = staffing_check(store, session_id)
    assert check["marshals_confirmed"] == 2
    assert check["first_aid_confirmed"] == 1
    assert check["marshal_shortfall"] == 0
    assert check["safely_staffed"] is True


def _camera(ctx_factory: Ctx, code: str, zone: str, retention: str = "30") -> Record:
    return security.add_camera(
        ctx_factory("operator"),
        {
            "code": code,
            "zone": zone,
            "retention_days": retention,
            "privacy_masked": "false",
            "installed_at": "2027-01-01T00:00:00Z",
        },
    )


def test_coverage_grouped_by_zone_and_status(ctx_factory: Ctx, store: Store) -> None:
    empty = security.coverage(ctx_factory("viewer"), {"at": "2027-02-01T10:00:00Z"})
    assert empty["by_zone"] == {}
    assert empty["critical_zones_blind"] == ["entrance", "plant_room", "box_office"]
    _camera(ctx_factory, "CAM1", "entrance")
    offline = _camera(ctx_factory, "CAM2", "entrance")
    store.transition("cameras", int(offline["id"]), "offline")
    retired = _camera(ctx_factory, "CAM3", "plant_room")
    store.transition("cameras", int(retired["id"]), "retired")
    _camera(ctx_factory, "CAM4", "concourse")
    coverage = security.coverage(ctx_factory("viewer"), {"at": "2027-02-01T10:00:00Z"})
    assert coverage["by_zone"] == {
        "entrance": {"online": 1, "offline": 1},
        "concourse": {"online": 1, "offline": 0},
    }
    assert coverage["critical_zones_blind"] == ["plant_room", "box_office"]


def test_purge_due_age_boundaries(ctx_factory: Ctx, store: Store) -> None:
    _camera(ctx_factory, "CAM1", "entrance", retention="30")
    _camera(ctx_factory, "CAM2", "concourse", retention="90")
    retired = _camera(ctx_factory, "CAM3", "rink_side", retention="7")
    store.transition("cameras", int(retired["id"]), "retired")
    # Installed 2027-01-01T00:00Z. At 2027-01-31T00:00Z the age is
    # exactly 30 days, which does not exceed a 30-day retention.
    assert security.purge_due(ctx_factory("manager"), {"at": "2027-01-31T00:00:00Z"}) == []
    # One second short of 31 days the whole-day age is still 30.
    assert security.purge_due(ctx_factory("manager"), {"at": "2027-01-31T23:59:59Z"}) == []
    # At 2027-03-15 the age is 73 days: 43 past CAM1's retention,
    # inside CAM2's 90 days, and CAM3 is retired out of the list.
    due = security.purge_due(ctx_factory("manager"), {"at": "2027-03-15T00:00:00Z"})
    assert due == [
        {
            "code": "CAM1",
            "zone": "entrance",
            "retention_days": 30,
            "purge_before_days_ago": 43,
        }
    ]


def test_grouped_primitives_refuse_bad_identifiers(store: Store) -> None:
    with pytest.raises(ValidationError, match="cannot group"):
        store.group_counts_compared(
            "cameras", "nope", (("installed_at", "<=", "2027-01-01T00:00:00Z"),)
        )
    with pytest.raises(ValidationError, match="cannot compare"):
        store.group_counts_compared(
            "cameras", "zone", (("installed_at", "=<", "2027-01-01T00:00:00Z"),)
        )
    with pytest.raises(ValidationError, match="cannot join"):
        store.group_counts_joined("han_matches", "han_courts", "nope", "surface")
    with pytest.raises(ValidationError, match="cannot age-check"):
        store.list_aged_over("cameras", "nope", "retention_days", datetime(2027, 3, 15, tzinfo=UTC))


def test_require_choice_message_unchanged() -> None:
    require_choice("surface", "wood", ("wood", "resin"))
    with pytest.raises(ValidationError, match="surface must be one of wood, resin"):
        require_choice("surface", "ice", ("wood", "resin"))
