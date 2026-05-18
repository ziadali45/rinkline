"""Volleyball services: sets, decider, substitutions, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import volleyball_club as vb
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
FIRST_SERVE = "2027-01-10T12:00:00Z"
POSITIONS = ("setter", "outside", "middle", "opposite", "outside", "middle", "libero")


def _team(store: Store, code: str, name: str) -> tuple[int, list[int]]:
    team = vb.add_team(store, code, name, "women")
    players = []
    for index, position in enumerate(POSITIONS, start=1):
        player = vb.add_player(
            store,
            f"{code}-{index}",
            f"{name} player {index}",
            f"{code.lower()}{index}@example.org",
            int(team["id"]),
            position,
            index,
            1 if index == 1 else 0,
        )
        players.append(int(player["id"]))
    return int(team["id"]), players


def _match(store: Store) -> tuple[int, int, int, list[int], int, list[int]]:
    court = vb.add_court(store, "VB-1", "Main hall", "women")
    assert court["net_height_mm"] == 2_240
    one, squad_one = _team(store, "VA", "Aces")
    two, squad_two = _team(store, "VB", "Blockers")
    match = vb.schedule_match(store, int(court["id"]), one, two, "member", FIRST_SERVE)
    assert match["fee_cents"] == 2_400
    vb.start_match(store, int(match["id"]))
    return int(match["id"]), int(court["id"]), one, squad_one, two, squad_two


def test_sets_close_match_in_decider(store: Store) -> None:
    match_id, court_id, one, _squad_one, _two, _squad_two = _match(store)
    with pytest.raises(ValidationError, match="not a finished set 1"):
        vb.record_set(store, match_id, 26, 23, 24, "2027-01-10T12:25:00Z")
    vb.record_set(store, match_id, 25, 23, 24, "2027-01-10T12:25:00Z")
    vb.record_set(store, match_id, 23, 25, 25, "2027-01-10T12:52:00Z")
    vb.record_set(store, match_id, 27, 25, 28, "2027-01-10T13:22:00Z")
    vb.record_set(store, match_id, 20, 25, 23, "2027-01-10T13:47:00Z")
    # The fifth set is scored to fifteen by construction.
    with pytest.raises(ValidationError, match="not a finished set 5"):
        vb.record_set(store, match_id, 14, 12, 16, "2027-01-10T14:05:00Z")
    decider = vb.record_set(store, match_id, 15, 13, 17, "2027-01-10T14:05:00Z")
    assert decider["match_winner_id"] == one
    match = store.get("vb_matches", match_id)
    assert (match["status"], match["sets_one"], match["sets_two"]) == ("finished", 3, 2)
    with pytest.raises(ConflictError, match="is finished"):
        vb.record_set(store, match_id, 25, 20, 22, "2027-01-10T14:30:00Z")
    position = vb.team_position(store, one)
    assert position["wins"] == 1
    assert (position["sets_won"], position["sets_lost"]) == (3, 2)
    assert position["points_won"] == 25 + 23 + 27 + 20 + 15
    assert position["points_lost"] == 23 + 25 + 25 + 25 + 13
    court = vb.court_position(store, court_id)
    assert (court["matches_finished"], court["sets"], court["fees_cents"]) == (1, 5, 2_400)


def test_substitution_cap_and_libero_swaps(store: Store) -> None:
    match_id, _court, one, squad_one, _two, squad_two = _match(store)
    setter, outside, middle, opposite, outside_two, middle_two, libero = squad_one
    # Libero swaps are free and read off the players themselves.
    swap = vb.record_substitution(
        store, match_id, one, 1, middle, libero, 8, 6, "2027-01-10T12:08:00Z"
    )
    assert swap["libero_swap"] == 1
    assert swap["substitutions_left"] == 6
    pairs = [
        (setter, outside_two),
        (outside, middle_two),
        (opposite, setter),
        (outside_two, outside),
        (middle_two, opposite),
        (setter, middle_two),
    ]
    for index, (off, on) in enumerate(pairs):
        row = vb.record_substitution(
            store, match_id, one, 1, off, on, 10 + index, 8, "2027-01-10T12:12:00Z"
        )
        assert row["substitutions_used"] == index + 1
    assert row["substitutions_left"] == 0
    with pytest.raises(ConflictError, match="6 substitutions"):
        vb.record_substitution(
            store, match_id, one, 1, outside, setter, 20, 15, "2027-01-10T12:18:00Z"
        )
    # A new set restores the cap.
    fresh = vb.record_substitution(
        store, match_id, one, 2, outside, setter, 3, 2, "2027-01-10T12:40:00Z"
    )
    assert fresh["substitutions_used"] == 1
    with pytest.raises(ValidationError, match="not on that team"):
        vb.record_substitution(
            store, match_id, one, 2, outside, squad_two[0], 4, 2, "2027-01-10T12:41:00Z"
        )


def test_squad_division_libero_captain_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    court = vb.add_court(store, "VB-9", "Side hall", "men")
    short, _squad = _team(store, "VS", "Short")
    full, _squad_two = _team(store, "VF", "Full")
    # Teams registered for women cannot take a men's court.
    with pytest.raises(ValidationError, match="court is set for men"):
        vb.schedule_match(store, int(court["id"]), short, full, "member", FIRST_SERVE)
    women_court = vb.add_court(store, "VB-8", "Women hall", "women")
    thin = vb.add_team(store, "VT", "Thin", "women")
    with pytest.raises(ConflictError, match="a side needs 6"):
        vb.schedule_match(
            store, int(women_court["id"]), int(thin["id"]), full, "member", FIRST_SERVE
        )
    with pytest.raises(ValidationError, match="libero cannot captain"):
        vb.add_player(store, "VX-1", "Libero Lou", "lou@example.org", full, "libero", 9, 1)
    match_id, _court_id, _one, _s1, _two, _s2 = _match(store)
    vb.record_set(store, match_id, 25, 23, 24, "2027-01-10T12:25:00Z")
    summary = vb.volleyball_summary(store, JAN, FEB)
    assert summary["matches"] == 1
    assert summary["sets"] == 1
    assert summary["players_by_position"]["libero"] == 4
    require_permission(ctx_factory("viewer").actor, "volleyball quote")
    require_permission(ctx_factory("operator").actor, "volleyball set")
    require_permission(ctx_factory("operator").actor, "volleyball substitution")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "volleyball players")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["volleyball quote"].handler(
        ctx_factory("viewer"),
        {"division": "men", "member_kind": "member", "points_won": "25", "points_lost": "20"},
    )
    assert quote["net_height_mm"] == 2_430
    cancelled = vb.cancel_match(store, match_id, "2027-01-08T12:00:00Z")
    assert cancelled["refund_cents"] == 1_200  # 48 hours out: the 50% tier
