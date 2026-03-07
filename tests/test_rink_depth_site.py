"""Rink depth site slices: conversion, sleds, costumes, permissions."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import (
    bootdrying,
    conversion,
    costumes,
    sleds,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def test_conversion_bootdrying_sleds_costumes_exact(store: Store, sheet: Record) -> None:
    assert conversion.panels_needed(1_800.0) == 900
    assert conversion.crew_hours_tenths(900) == 150
    assert bootdrying.cycle_energy_wh(20, 60) == 1_200
    assert sleds.bucket_fits(340, 365) is True
    assert sleds.bucket_fits(340, 390) is False
    assert costumes.alteration_cents(4) == 800 + 480
    assert costumes.deposit_cents(50_000) == 20_000
    plan = store.create(
        "floor_conversions",
        {
            "sheet_id": sheet["id"],
            "event_kind": "concert",
            "starts_at": "2027-05-01T08:00:00Z",
            "ends_at": "2027-05-03T08:00:00Z",
            "crew_size": 6,
            "cost_cents": 120_000,
        },
    )
    assert plan["panels"] == 900


def test_depth_sensitive_commands_need_manager(ctx_factory: Ctx) -> None:
    sensitive = (
        "concussion assessments",
        "billets families",
        "bursaries applications",
        "tryouts ranking",
        "complaints list",
        "mailing subscribers",
        "parties host-swaps",
        "parties feedback-followups",
        "sleds fittings",
        "costumes hires",
    )
    for command in sensitive:
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("curling catalogue", "trophies honours", "schools quote"):
        require_permission(ctx_factory("viewer").actor, command)
