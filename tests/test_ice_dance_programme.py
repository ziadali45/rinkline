"""Ice dance programme tests, split from the grouped programme file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import ice_dance
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_ice_dance_tempo_marks_and_pairing_gaps(ctx_factory: Ctx, store: Store) -> None:
    # Dutch waltz: 48 beats at 138 bpm; two repeats take 41.7 s.
    assert ice_dance.dance_seconds_tenths("dutch_waltz", 2) == 417
    assert ice_dance.dance_seconds_tenths("canasta_tango", 1) == 161
    with pytest.raises(ValidationError, match="unknown pattern dance"):
        ice_dance.dance_seconds_tenths("moonwalk", 1)
    # Three judges offer 180 tenths; 108 is exactly the 60% pass.
    assert ice_dance.pass_bps(108, 3) == 6000
    assert ice_dance.pass_bps(107, 3) == 5944
    with pytest.raises(ValidationError, match="must be 0-180"):
        ice_dance.pass_bps(181, 3)
    lead = store.create(
        "dance_partners",
        {"skater_name": "Larry Lead", "role": "lead", "level": "bronze", "height_cm": 180},
    )
    gold = store.create(
        "dance_partners",
        {"skater_name": "Gina Gold", "role": "follow", "level": "gold", "height_cm": 165},
    )
    with pytest.raises(ConflictError, match="are 4 apart"):
        ice_dance.pair_partners(
            store, int(lead["id"]), int(gold["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
        )
    tall = store.create(
        "dance_partners",
        {"skater_name": "Tess Tall", "role": "follow", "level": "bronze", "height_cm": 149},
    )
    with pytest.raises(ConflictError, match="height gap 31 cm"):
        ice_dance.pair_partners(
            store, int(lead["id"]), int(tall["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
        )
    follow = store.create(
        "dance_partners",
        {"skater_name": "Fay Follow", "role": "follow", "level": "pre_silver", "height_cm": 165},
    )
    with pytest.raises(ConflictError, match="registered as a follow"):
        ice_dance.pair_partners(
            store, int(follow["id"]), int(gold["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
        )
    pairing = ice_dance.pair_partners(
        store, int(lead["id"]), int(follow["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
    )
    assert pairing["status"] == "active"
    assert [row["skater_name"] for row in ice_dance.unpaired_partners(store, "follow")] == [
        "Gina Gold",
        "Tess Tall",
    ]
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "icedance partners")
    require_permission(ctx_factory("operator").actor, "icedance pair")


def test_ice_dance_pass_promotes_only_partner_at_dance_level(store: Store) -> None:
    lead = store.create(
        "dance_partners",
        {"skater_name": "Larry Lead", "role": "lead", "level": "bronze", "height_cm": 180},
    )
    follow = store.create(
        "dance_partners",
        {"skater_name": "Fay Follow", "role": "follow", "level": "pre_silver", "height_cm": 165},
    )
    pairing = ice_dance.pair_partners(
        store, int(lead["id"]), int(follow["id"]), "willow_waltz", "2027-01-05T09:00:00Z"
    )
    pid = int(pairing["id"])
    retry = ice_dance.record_test(store, pid, "willow_waltz", "2027-01-20T09:00:00Z", 3, 107)
    assert retry["verdict"] == "retry"
    assert retry["promoted"] == []
    passed = ice_dance.record_test(store, pid, "willow_waltz", "2027-02-03T09:00:00Z", 3, 108)
    assert passed["pass_bps"] == 6000
    assert passed["verdict"] == "pass"
    # Willow waltz is a bronze dance: the bronze lead promotes, the
    # pre-silver follow is already past it and stays.
    assert passed["promoted"] == ["Larry Lead"]
    assert store.get("dance_partners", int(lead["id"]))["level"] == "pre_silver"
    assert store.get("dance_partners", int(follow["id"]))["level"] == "pre_silver"
    position = ice_dance.partner_position(store, "Larry Lead")
    assert position["tests"] == 2
    assert position["tests_passed"] == 1
    assert position["best_pass_bps"] == 6000
    summary = ice_dance.dance_summary(store, JAN, MAR)
    assert summary["tests"] == 2
    assert summary["pass_rate_bps"] == 5000
    assert summary["by_dance"]["willow_waltz"] == 2
    with pytest.raises(ConflictError, match="no dance partner named"):
        ice_dance.partner_position(store, "Nobody Here")
