"""Judo services: scores, hansoku-make, golden score, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import judo_club as judo
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T14:00:00Z"


def _contest(store: Store, tag: str = "1") -> tuple[int, int, int, int]:
    mat = judo.add_mat(store, f"JD-{tag}", "Main mat", 50)
    one = judo.add_judoka(
        store, f"JJ-{tag}A", "Throw Theo", f"theo{tag}@example.org", 72_400, "1st_dan"
    )
    two = judo.add_judoka(
        store, f"JJ-{tag}B", "Hold Hana", f"hana{tag}@example.org", 71_900, "1st_kyu"
    )
    assert one["weight_class"] == two["weight_class"] == "73kg"
    contest = judo.schedule_contest(
        store, int(mat["id"]), int(one["id"]), int(two["id"]), "member", START
    )
    assert contest["fee_cents"] == 900
    judo.start_contest(store, int(contest["id"]))
    return int(contest["id"]), int(mat["id"]), int(one["id"]), int(two["id"])


def test_two_waza_ari_close_contest(store: Store) -> None:
    contest_id, mat_id, one, two = _contest(store)
    first = judo.record_score(
        store, contest_id, one, "waza_ari", "seoi_nage", 0, 65, "2027-01-17T14:01:05Z"
    )
    assert first["winner_id"] == 0
    assert first["board"]["waza_ari_one"] == 1
    # A hold claimed as ippon must last the twenty seconds.
    with pytest.raises(ValidationError, match="scores waza_ari"):
        judo.record_score(
            store, contest_id, two, "ippon", "kesa_gatame", 12, 120, "2027-01-17T14:02:00Z"
        )
    held = judo.record_score(
        store, contest_id, two, "waza_ari", "kesa_gatame", 12, 120, "2027-01-17T14:02:00Z"
    )
    assert held["board"]["waza_ari_two"] == 1
    closing = judo.record_score(
        store, contest_id, one, "waza_ari", "uchi_mata", 0, 190, "2027-01-17T14:03:10Z"
    )
    assert closing["winner_id"] == one
    contest = store.get("judo_contests", contest_id)
    assert contest["status"] == "finished"
    assert contest["seconds_fought"] == 190
    assert contest["golden_score"] == 0
    with pytest.raises(ConflictError, match="is finished"):
        judo.record_score(
            store, contest_id, two, "ippon", "osoto_gari", 0, 200, "2027-01-17T14:03:20Z"
        )
    position = judo.judoka_position(store, one)
    assert (position["wins"], position["waza_ari"], position["ippons"]) == (1, 2, 0)
    mat = judo.mat_position(store, mat_id)
    assert (mat["contests_finished"], mat["scores"], mat["fees_cents"]) == (1, 3, 900)


def test_third_shido_loses_and_golden_score_decides(store: Store) -> None:
    contest_id, _mat_id, one, two = _contest(store)
    judo.record_score(store, contest_id, one, "waza_ari", "ko_uchi_gari", 0, 40, START)
    for at in (80, 130):
        judo.record_score(store, contest_id, one, "shido", "passivity", 0, at, START)
    closing = judo.record_score(store, contest_id, one, "shido", "false_attack", 0, 175, START)
    assert closing["winner_id"] == two  # hansoku-make despite the lead
    assert store.get("judo_contests", contest_id)["status"] == "finished"
    # A fresh contest level at full time runs into golden score.
    second_id, _mat, first, second = _contest(store, "2")
    with pytest.raises(ConflictError, match="golden score continues"):
        judo.finish_contest(store, second_id, 240)
    judo.record_score(store, second_id, second, "shido", "stepping_out", 0, 265, START)
    # The shido alone does not close it; the referee closes on it.
    assert store.get("judo_contests", second_id)["status"] == "fighting"
    finished = judo.finish_contest(store, second_id, 265)
    assert finished["winner_id"] == first
    assert finished["golden_score"] == 1
    position = judo.judoka_position(store, first)
    assert position["golden_score_wins"] == 1


def test_class_mismatch_cancel_permissions_and_cli(store: Store, ctx_factory: Ctx) -> None:
    mat = judo.add_mat(store, "JD-9", "Side mat", 32)
    light = judo.add_judoka(store, "JJ-8", "Light Lou", "lou@example.org", 65_000, "2nd_kyu")
    heavy = judo.add_judoka(store, "JJ-9", "Heavy Hal", "hal@example.org", 95_000, "1st_dan")
    with pytest.raises(ValidationError, match="classes must match"):
        judo.schedule_contest(
            store, int(mat["id"]), int(light["id"]), int(heavy["id"]), "member", START
        )
    contest_id, _mat_id, one, _two = _contest(store)
    judo.record_score(store, contest_id, one, "ippon", "ippon_seoi_nage", 0, 30, START)
    summary = judo.judo_summary(store, JAN, FEB)
    assert summary["contests"] == 1
    assert summary["scores_by_kind"]["ippon"] == 1
    assert summary["judoka_by_class"]["73kg"] == 2
    require_permission(ctx_factory("viewer").actor, "judo quote")
    require_permission(ctx_factory("operator").actor, "judo score")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "judo judoka")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["judo quote"].handler(
        ctx_factory("viewer"),
        {"bodyweight_grams": "72400", "member_kind": "member", "hold_seconds": "20"},
    )
    assert quote["hold_score"] == "ippon"
    third_id, _m, _o, _t = _contest(store, "3")
    cancelled = judo.cancel_contest(store, third_id, "2027-01-16T14:00:00Z")
    assert cancelled["refund_cents"] == 360  # 24 hours out: the 40% tier
