"""Gymnastics services: apparatus gate, routines, team totals."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import gymnastics_club as gym
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T10:00:00Z"


def _meet(store: Store) -> tuple[int, int, int]:
    for kind in gym.APPARATUS:
        gym.add_apparatus(store, f"APP-{kind}", f"{kind} rig", kind, 200)
    gymnast = gym.add_gymnast(store, "GYM-1", "Beam Bea", "bea@example.org", "intermediate")
    team = gym.add_team(store, "TEAM-1", "North hall", "intermediate")
    meet = gym.schedule_meet(store, "MEET-1", "Winter cup", START)
    gym.start_meet(store, int(meet["id"]))
    entry = gym.enter_meet(store, int(meet["id"]), int(gymnast["id"]), int(team["id"]), "member")
    assert entry["fee_cents"] == 1_800
    return int(entry["id"]), int(meet["id"]), int(team["id"])


def test_meet_needs_every_apparatus_in_service(store: Store) -> None:
    gym.add_apparatus(store, "APP-floor", "Floor", "floor", 200)
    with pytest.raises(ConflictError, match="no vault apparatus"):
        gym.schedule_meet(store, "MEET-0", "Too soon", START)


def test_four_routines_close_entry_with_exact_total(store: Store) -> None:
    entry_id, meet_id, team_id = _meet(store)
    # A novice-capped declaration is refused at intermediate cap.
    with pytest.raises(ValidationError, match="at most 550"):
        gym.record_routine(store, entry_id, "floor", 551, 900, 0, "2027-01-17T10:05:00Z")
    first = gym.record_routine(store, entry_id, "floor", 540, 865, 30, "2027-01-17T10:05:00Z")
    assert first["score_hundredths"] == 1_375
    assert first["entry_closed"] == 0
    with pytest.raises(ConflictError, match="already recorded"):
        gym.record_routine(store, entry_id, "floor", 500, 900, 0, "2027-01-17T10:06:00Z")
    gym.record_routine(store, entry_id, "vault", 400, 800, 0, "2027-01-17T10:20:00Z")
    gym.record_routine(store, entry_id, "bars", 300, 800, 0, "2027-01-17T10:40:00Z")
    closing = gym.record_routine(store, entry_id, "beam", 425, 900, 0, "2027-01-17T11:00:00Z")
    assert closing["entry_closed"] == 1
    assert closing["total_hundredths"] == 5_000
    entry = store.get("gym_entries", entry_id)
    assert (entry["status"], entry["total_hundredths"]) == ("finished", 5_000)
    team = gym.team_position(store, meet_id, team_id)
    assert team["team_total_hundredths"] == 5_000
    assert team["counting_totals_hundredths"] == [5_000]
    finished = gym.finish_meet(store, meet_id)
    assert finished["status"] == "finished"


def test_level_mismatch_duplicate_and_withdrawal(store: Store) -> None:
    entry_id, meet_id, team_id = _meet(store)
    novice = gym.add_gymnast(store, "GYM-2", "New Nina", "nina@example.org", "novice")
    with pytest.raises(ValidationError, match="competes at novice"):
        gym.enter_meet(store, meet_id, int(novice["id"]), team_id, "junior")
    gymnast_id = int(store.get("gym_entries", entry_id)["gymnast_id"])
    with pytest.raises(ConflictError, match="already entered"):
        gym.enter_meet(store, meet_id, gymnast_id, team_id, "member")
    withdrawn = gym.withdraw_entry(store, entry_id, "2027-01-09T10:00:00Z")
    assert withdrawn["refund_cents"] == 1_620
    position = gym.gymnast_position(store, gymnast_id)
    assert position["entries_finished"] == 0
    assert position["fees_cents"] == 0  # withdrawn fees leave the register


def test_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    entry_id, _meet_id, _team_id = _meet(store)
    gym.record_routine(store, entry_id, "floor", 540, 865, 30, "2027-01-17T10:05:00Z")
    summary = gym.gymnastics_summary(store, JAN, FEB)
    assert summary["meets"] == 1
    assert summary["routines"] == 1
    assert summary["routine_points_hundredths"] == 1_375
    assert summary["gymnasts_by_level"]["intermediate"] == 1
    apparatus = gym.apparatus_position(store, "floor")
    assert (apparatus["routines"], apparatus["best_hundredths"]) == (1, 1_375)
    assert apparatus["average_hundredths"] == 1_375
    table = gym.medal_table(store, _meet_id)
    assert table["medal_table"] == []  # entry not finished yet
    entry_pos = gym.entry_position(store, entry_id)
    assert entry_pos["apparatus_remaining"] == ["vault", "bars", "beam"]
    assert entry_pos["running_total_hundredths"] == 1_375
    require_permission(ctx_factory("viewer").actor, "gymnastics quote")
    require_permission(ctx_factory("operator").actor, "gymnastics routine")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "gymnastics gymnasts")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["gymnastics quote"].handler(
        ctx_factory("viewer"),
        {
            "level": "intermediate",
            "member_kind": "member",
            "difficulty_hundredths": "540",
            "execution_hundredths": "865",
            "penalty_hundredths": "30",
        },
    )
    assert quote["score_hundredths"] == 1_375
