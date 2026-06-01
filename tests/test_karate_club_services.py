"""Karate services: senshu, eight-point lead, kata, gradings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import karate_club as kar
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T14:30:00Z"


def _bout(store: Store) -> tuple[int, int, int]:
    dojo = kar.add_dojo(store, "DOJO-1", "North dojo", 64)
    aka = kar.add_karateka(store, "KAR-1", "Aka Ana", "ana@example.org", "brown")
    ao = kar.add_karateka(store, "KAR-2", "Ao Ola", "ola@example.org", "blue")
    bout = kar.schedule_bout(store, int(dojo["id"]), int(aka["id"]), int(ao["id"]), START, "member")
    assert bout["fee_cents"] == 1_100
    kar.start_bout(store, int(bout["id"]))
    return int(bout["id"]), int(aka["id"]), int(ao["id"])


def test_eight_point_lead_ends_bout_and_sets_senshu(store: Store) -> None:
    bout_id, aka_id, ao_id = _bout(store)
    first = kar.record_score(store, bout_id, aka_id, "ippon", "2027-01-17T14:01:00Z")
    assert first["senshu_id"] == aka_id
    assert (first["aka_points"], first["ao_points"]) == (3, 0)
    kar.record_score(store, bout_id, ao_id, "yuko", "2027-01-17T14:02:00Z")
    kar.record_score(store, bout_id, aka_id, "ippon", "2027-01-17T14:03:00Z")
    closing = kar.record_score(store, bout_id, aka_id, "ippon", "2027-01-17T14:04:00Z")
    assert (closing["aka_points"], closing["ao_points"]) == (9, 1)
    assert closing["bout_closed"] == 1
    assert closing["winner_id"] == aka_id
    assert store.get("kar_bouts", bout_id)["status"] == "finished"
    with pytest.raises(ConflictError, match="finished"):
        kar.record_score(store, bout_id, ao_id, "yuko", "2027-01-17T14:05:00Z")
    position = kar.karateka_position(store, aka_id)
    assert (position["wins"], position["points_scored"]) == (1, 9)


def test_level_bout_decided_by_senshu_at_time(store: Store) -> None:
    bout_id, aka_id, ao_id = _bout(store)
    kar.record_score(store, bout_id, ao_id, "waza_ari", "2027-01-17T14:01:00Z")
    kar.record_score(store, bout_id, aka_id, "waza_ari", "2027-01-17T14:02:00Z")
    finished = kar.finish_bout(store, bout_id)
    assert finished["winner_id"] == ao_id  # ao scored first
    assert (finished["aka_points"], finished["ao_points"]) == (2, 2)
    card = kar.bout_position(store, bout_id)
    assert card["scores_by_kind"]["waza_ari"] == 2
    assert card["senshu_id"] == ao_id


def test_kata_and_grading_move_the_register(store: Store) -> None:
    _bout_id, aka_id, _ao_id = _bout(store)
    kata = kar.record_kata(
        store,
        aka_id,
        "900,800,820,780,700",
        "850,800,810,790,750",
        "2027-01-17T15:00:00Z",
    )
    assert kata["total_hundredths"] == 2_400
    failed = kar.record_grading(store, aka_id, 0, "2027-01-18T10:00:00Z")
    assert failed["grade_now"] == "brown"
    assert failed["fee_cents"] == 4_000  # dan grading, pass or fail
    passed = kar.record_grading(store, aka_id, 1, "2027-01-25T10:00:00Z")
    assert passed["grade_now"] == "black_1"
    assert store.get("kar_karateka", aka_id)["grade"] == "black_1"
    position = kar.karateka_position(store, aka_id)
    assert position["best_kata_hundredths"] == 2_400
    assert position["gradings_passed"] == 1
    with pytest.raises(ValidationError, match="passed must be"):
        kar.record_grading(store, aka_id, 2, "2027-01-26T10:00:00Z")


def test_cancel_summary_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    dojo = kar.add_dojo(store, "DOJO-9", "South dojo", 32)
    aka = kar.add_karateka(store, "KAR-9", "Aka Aya", "aya@example.org", "green")
    ao = kar.add_karateka(store, "KAR-8", "Ao Oli", "oli@example.org", "green")
    bout = kar.schedule_bout(store, int(dojo["id"]), int(aka["id"]), int(ao["id"]), START, "guest")
    cancelled = kar.cancel_bout(store, int(bout["id"]), "2027-01-09T14:00:00Z")
    assert cancelled["refund_cents"] == 1_530
    summary = kar.karate_summary(store, JAN, FEB)
    assert summary["bouts"] == 1
    assert summary["karateka_by_grade"]["green"] == 2
    dojo_pos = kar.dojo_position(store, int(dojo["id"]))
    assert (dojo_pos["bouts"], dojo_pos["bouts_finished"]) == (1, 0)
    grade_pos = kar.grade_position(store, "green")
    assert (grade_pos["holders"], grade_pos["best_kata_band"]) == (2, "none")
    technique_pos = kar.technique_position(store, "ippon")
    assert (technique_pos["scores"], technique_pos["share_bp"]) == (0, 0)
    require_permission(ctx_factory("viewer").actor, "karate quote")
    require_permission(ctx_factory("operator").actor, "karate score")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "karate karateka")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["karate quote"].handler(
        ctx_factory("viewer"),
        {
            "member_kind": "member",
            "grade": "brown",
            "technical_scores": "900,800,820,780,700",
            "athletic_scores": "850,800,810,790,750",
        },
    )
    assert quote["kata_total_hundredths"] == 2_400
