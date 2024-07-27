"""Scoreboard: brightness caps, safety pre-emption, dark faults."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import scoreboard
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def display(ctx: Ctx, code: str = "MAIN", kind: str = "centre_hung") -> Record:
    return scoreboard.add_display(
        ctx("manager"),
        {
            "code": code,
            "kind": kind,
            "width_mm": "6000",
            "height_mm": "3000",
            "brightness_nits": "5000" if kind == "centre_hung" else "1000",
            "powered_from_hour": "6",
            "powered_to_hour": "23",
        },
    )


def schedule(
    ctx: Ctx,
    entry_display: Record,
    kind: str = "score",
    starts: str = "2027-02-01T18:00:00Z",
    ends: str = "2027-02-01T20:30:00Z",
) -> Record:
    return scoreboard.schedule(
        ctx("operator"),
        {
            "display_id": str(entry_display["id"]),
            "kind": kind,
            "title": f"{kind} slot",
            "starts_at": starts,
            "ends_at": ends,
        },
    )


def test_brightness_cap_by_kind(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="caps at 1500 nits"):
        scoreboard.add_display(
            ctx_factory("manager"),
            {
                "code": "CONC",
                "kind": "concourse",
                "width_mm": "2000",
                "height_mm": "1000",
                "brightness_nits": "3000",
                "powered_from_hour": "6",
                "powered_to_hour": "23",
            },
        )


def test_slot_length_and_powered_window(ctx_factory: Ctx) -> None:
    entry_display = display(ctx_factory)
    with pytest.raises(ValidationError, match="sponsor slot runs at most 5"):
        schedule(
            ctx_factory,
            entry_display,
            kind="sponsor",
            starts="2027-02-01T17:00:00Z",
            ends="2027-02-01T17:10:00Z",
        )
    with pytest.raises(ValidationError, match="powered window"):
        schedule(
            ctx_factory,
            entry_display,
            starts="2027-02-01T22:00:00Z",
            ends="2027-02-01T23:30:00Z",
        )


def test_safety_preempts_but_nothing_preempts_safety(ctx_factory: Ctx) -> None:
    entry_display = display(ctx_factory)
    schedule(ctx_factory, entry_display)
    safety = schedule(
        ctx_factory,
        entry_display,
        kind="safety",
        starts="2027-02-01T19:00:00Z",
        ends="2027-02-01T19:10:00Z",
    )
    assert safety["status"] == "scheduled"
    with pytest.raises(ConflictError, match="overlaps slot"):
        schedule(
            ctx_factory,
            entry_display,
            kind="announcement",
            starts="2027-02-01T19:05:00Z",
            ends="2027-02-01T19:15:00Z",
        )
    playlist = scoreboard.playlist(
        ctx_factory("viewer"),
        {"display_id": str(entry_display["id"]), "at": "2027-02-01T12:00:00Z"},
    )
    pre_empted = [row for row in playlist if row["pre_empted"]]
    assert [row["kind"] for row in pre_empted] == ["score"]


def test_fault_darkens_until_restored(ctx_factory: Ctx) -> None:
    entry_display = display(ctx_factory)
    fault = scoreboard.report_fault(
        ctx_factory("operator"),
        {
            "display_id": str(entry_display["id"]),
            "reported_at": "2027-02-01T09:00:00Z",
            "symptom": "half the tiles dark",
        },
    )
    with pytest.raises(ConflictError, match="is dark"):
        schedule(ctx_factory, entry_display)
    scoreboard.restore(
        ctx_factory("manager"), {"id": str(fault["id"]), "at": "2027-02-01T11:30:00Z"}
    )
    assert schedule(ctx_factory, entry_display)["status"] == "scheduled"
    report = scoreboard.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-02-02T00:00:00Z"},
    )
    assert report["dark_minutes"] == 150


def test_permissions(ctx_factory: Ctx) -> None:
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "scoreboard restore")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "scoreboard schedule")
