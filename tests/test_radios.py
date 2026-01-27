"""Radios: battery boundaries, licence gate, issue and loss.

Split verbatim from ``test_untested_money`` so the radio slice
carries its own per-slice test file.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import radios
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_radio_battery_boundaries() -> None:
    assert radios.battery_spent(500) is False
    assert radios.battery_spent(501) is True
    assert radios.battery_ok(500, 80) is True
    assert radios.battery_ok(500, 79) is False
    assert radios.battery_ok(501, 100) is False
    with pytest.raises(ValidationError, match="charge_pct must be 0-100"):
        radios.battery_ok(10, 101)


def test_radio_licence_battery_issue_return_and_loss(ctx_factory: Ctx, store: Store) -> None:
    channel = radios.license_channel(store, "matchday", "uhf", 446_000, "2027-06-01T00:00:00Z")
    handset = radios.register_handset(store, "RAD-1", int(channel["id"]), 620, 18_000)
    hid = int(handset["id"])
    with pytest.raises(ConflictError, match="not matchday-issuable"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T23:00:00Z", 100
        )
    swap = radios.swap_battery(store, hid, "2027-01-16T17:00:00Z", 12, "operator-one")
    assert swap["old_cycles"] == 620
    assert swap["new_cycles"] == 12
    with pytest.raises(ConflictError, match="not matchday-issuable"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T23:00:00Z", 79
        )
    with pytest.raises(ValidationError, match="due_at must sit after"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T18:00:00Z", 95
        )
    issue = radios.issue_handset(
        store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T23:00:00Z", 95
    )
    assert store.get("radio_handsets", hid)["status"] == "issued"
    radios.return_handset(store, int(issue["id"]), "2027-01-16T22:30:00Z")
    assert store.get("radio_handsets", hid)["status"] == "in_store"
    # Past the licence expiry the handset stays in store.
    with pytest.raises(ConflictError, match="licence expired"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-06-02T18:00:00Z", "2027-06-02T23:00:00Z", 95
        )
    second = radios.issue_handset(
        store, hid, "Steward Sam", "2027-01-17T18:00:00Z", "2027-01-17T23:00:00Z", 95
    )
    lost = radios.mark_lost(store, int(second["id"]), "2027-01-17T22:00:00Z")
    assert lost["charge_cents"] == 18_000
    assert store.get("radio_handsets", hid)["status"] == "lost"
    summary = radios.radio_summary(store, JAN, FEB)
    assert summary["issues"] == 2
    assert summary["returned"] == 1
    assert summary["lost"] == 1
    assert summary["lost_charge_cents"] == 18_000
    assert summary["battery_swaps"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "radios issues")
    require_permission(ctx_factory("viewer").actor, "radios handsets")
