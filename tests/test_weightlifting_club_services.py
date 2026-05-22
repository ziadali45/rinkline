"""Weightlifting services: attempts, totals, bomb-outs, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import weightlifting_club as wl
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-17T10:00:00Z"


def _entry(store: Store) -> tuple[int, int, int]:
    platform = wl.add_platform(store, "WL-1", "Main platform", 9)
    lifter = wl.add_lifter(store, "WLF-1", "Snatch Sara", "sara@example.org", 72_400)
    assert lifter["weight_class"] == "73kg"
    meet = wl.schedule_meet(store, "MEET-1", "Winter open", int(platform["id"]), START)
    wl.start_meet(store, int(meet["id"]))
    entry = wl.enter_meet(store, int(meet["id"]), int(lifter["id"]), "member")
    assert entry["fee_cents"] == 1_500
    return int(entry["id"]), int(meet["id"]), int(lifter["id"])


def test_attempts_total_and_score_close_entry(store: Store) -> None:
    entry_id, meet_id, lifter_id = _entry(store)
    # The clean and jerk waits for the snatch to finish.
    with pytest.raises(ConflictError, match="snatch finishes"):
        wl.record_attempt(store, entry_id, "clean_jerk", 130, 1, "2027-01-17T10:05:00Z")
    wl.record_attempt(store, entry_id, "snatch", 100, 1, "2027-01-17T10:10:00Z")
    # After a good lift the bar must rise.
    with pytest.raises(ValidationError, match="at least 101"):
        wl.record_attempt(store, entry_id, "snatch", 100, 1, "2027-01-17T10:15:00Z")
    wl.record_attempt(store, entry_id, "snatch", 105, 0, "2027-01-17T10:15:00Z")
    # After a miss the same weight may be retaken.
    third = wl.record_attempt(store, entry_id, "snatch", 105, 1, "2027-01-17T10:20:00Z")
    assert third["best_snatch_kg"] == 105
    assert third["entry_closed"] == 0
    wl.record_attempt(store, entry_id, "clean_jerk", 130, 1, "2027-01-17T11:00:00Z")
    wl.record_attempt(store, entry_id, "clean_jerk", 136, 0, "2027-01-17T11:05:00Z")
    closing = wl.record_attempt(store, entry_id, "clean_jerk", 136, 1, "2027-01-17T11:10:00Z")
    assert closing["entry_closed"] == 1
    assert closing["total_kg"] == 241
    assert closing["score_points"] == 279  # 241 * 11600 // 10000
    entry = store.get("wl_entries", entry_id)
    assert entry["status"] == "finished"
    assert (entry["best_snatch_kg"], entry["best_clean_jerk_kg"]) == (105, 136)
    with pytest.raises(ConflictError, match="is finished"):
        wl.record_attempt(store, entry_id, "snatch", 110, 1, "2027-01-17T11:15:00Z")
    position = wl.lifter_position(store, lifter_id)
    assert position["best_total_kg"] == 241
    assert (position["attempts"], position["good_attempts"]) == (6, 4)
    meet = wl.meet_position(store, meet_id)
    assert (meet["entries_finished"], meet["attempts"], meet["fees_cents"]) == (1, 6, 1_500)
    finished = wl.finish_meet(store, meet_id)
    assert finished["status"] == "finished"


def test_bomb_out_scores_zero_and_withdrawal_refund(store: Store) -> None:
    entry_id, meet_id, lifter_id = _entry(store)
    for weight in (110, 110, 112):
        wl.record_attempt(store, entry_id, "snatch", weight, 0, "2027-01-17T10:10:00Z")
    # A strong jerk cannot rescue a bombed snatch.
    wl.record_attempt(store, entry_id, "clean_jerk", 140, 1, "2027-01-17T11:00:00Z")
    wl.record_attempt(store, entry_id, "clean_jerk", 145, 1, "2027-01-17T11:05:00Z")
    closing = wl.record_attempt(store, entry_id, "clean_jerk", 150, 1, "2027-01-17T11:10:00Z")
    assert closing["total_kg"] == 0
    assert closing["score_points"] == 0
    entry = store.get("wl_entries", entry_id)
    assert entry["status"] == "bombed_out"
    assert entry["best_clean_jerk_kg"] == 150
    position = wl.lifter_position(store, lifter_id)
    assert (position["bomb_outs"], position["best_total_kg"]) == (1, 0)
    # A second entry withdrawn a week out refunds at the top tier.
    other = wl.add_lifter(store, "WLF-2", "Jerk Jo", "jo@example.org", 60_500)
    second = wl.enter_meet(store, meet_id, int(other["id"]), "guest")
    with pytest.raises(ConflictError, match="already entered"):
        wl.enter_meet(store, meet_id, int(other["id"]), "guest")
    withdrawn = wl.withdraw_entry(store, int(second["id"]), "2027-01-09T10:00:00Z")
    assert withdrawn["refund_cents"] == 1_980  # 2200 at the 90% tier


def test_bar_mass_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    bar = wl.add_bar(store, "BAR-1", "womens")
    assert bar["bar_kg"] == 15
    with pytest.raises(ValidationError, match="bar_kind"):
        wl.add_bar(store, "BAR-2", "ez_curl")
    entry_id, _meet_id, _lifter_id = _entry(store)
    wl.record_attempt(store, entry_id, "snatch", 100, 1, "2027-01-17T10:10:00Z")
    summary = wl.weightlifting_summary(store, JAN, FEB)
    assert summary["meets"] == 1
    assert summary["attempts"] == 1
    assert summary["lifters_by_class"]["73kg"] == 1
    assert summary["bars_by_kind"]["womens"] == 1
    require_permission(ctx_factory("viewer").actor, "weightlifting quote")
    require_permission(ctx_factory("operator").actor, "weightlifting attempt")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "weightlifting lifters")
    from rinkline.cli_registry import COMMANDS

    quote = COMMANDS["weightlifting quote"].handler(
        ctx_factory("viewer"),
        {"bodyweight_grams": "72400", "member_kind": "member", "total_kg": "241"},
    )
    assert quote["weight_class"] == "73kg"
