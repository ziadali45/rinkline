"""Per-slice tests for press_box, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import press_box
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_press_box_mixed_zone_window_bounds() -> None:
    assert press_box.mixed_zone_minutes("2027-01-10T22:00:00Z", "2027-01-10T23:30:00Z") == 90
    with pytest.raises(ValidationError, match="limit is 90"):
        press_box.mixed_zone_minutes("2027-01-10T22:00:00Z", "2027-01-10T23:31:00Z")
    with pytest.raises(ValidationError, match="must end after it starts"):
        press_box.mixed_zone_minutes("2027-01-10T22:00:00Z", "2027-01-10T22:00:00Z")


def test_press_accreditation_capacity_duplicate_and_window(ctx_factory: Ctx, store: Store) -> None:
    game = store.create(
        "press_games",
        {"game_label": "Derby night", "starts_at": "2027-01-16T19:00:00Z", "press_capacity": 2},
    )
    gid = int(game["id"])
    first = press_box.accredit(store, gid, "Rita Reporter", "Daily Ice", "press_box", None, None)
    assert first["press_seats_left"] == 1
    press_box.accredit(store, gid, "Paul Press", "Weekly Puck", "press_box", None, None)
    with pytest.raises(ConflictError, match="holds 2 and is full"):
        press_box.accredit(store, gid, "Late Larry", "Daily Ice", "press_box", None, None)
    with pytest.raises(ConflictError, match="already holds accreditation"):
        press_box.accredit(
            store,
            gid,
            "Rita Reporter",
            "Daily Ice",
            "mixed_zone",
            "2027-01-16T22:00:00Z",
            "2027-01-16T22:45:00Z",
        )
    with pytest.raises(ValidationError, match="must name its window"):
        press_box.accredit(store, gid, "Mia Mixed", "Daily Ice", "mixed_zone", None, None)
    mixed = press_box.accredit(
        store,
        gid,
        "Mia Mixed",
        "Daily Ice",
        "mixed_zone",
        "2027-01-16T22:00:00Z",
        "2027-01-16T22:45:00Z",
    )
    assert mixed["press_seats_left"] == 0  # mixed zone takes no press seat
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "pressbox accredit")
    require_permission(ctx_factory("operator").actor, "pressbox bib-issue")


def test_press_no_shows_bib_deposit_charge_and_outlet_flag(store: Store) -> None:
    game = store.create(
        "press_games",
        {"game_label": "Derby night", "starts_at": "2027-01-16T19:00:00Z", "press_capacity": 10},
    )
    gid = int(game["id"])
    photo = press_box.accredit(store, gid, "Pete Photo", "Daily Ice", "photo_position", None, None)
    press_box.collect(store, int(photo["id"]), "2027-01-16T18:00:00Z")
    bib = store.create("photo_bibs", {"bib_number": 7})
    issue = press_box.issue_bib(store, int(bib["id"]), int(photo["id"]), "2027-01-16T18:05:00Z")
    assert issue["deposit_cents"] == 2500
    assert issue["bib_number"] == 7
    returned = press_box.return_bib(store, int(issue["id"]), "2027-01-16T22:00:00Z")
    assert returned["charged_cents"] == 0
    assert store.get("photo_bibs", int(bib["id"]))["status"] == "in_stock"
    second = press_box.issue_bib(store, int(bib["id"]), int(photo["id"]), "2027-01-16T22:05:00Z")
    charged = press_box.charge_bib(store, int(second["id"]), "2027-01-17T09:00:00Z")
    assert charged["charged_cents"] == 2500
    assert store.get("photo_bibs", int(bib["id"]))["status"] == "lost"
    for name in ("Absent One", "Absent Two", "Absent Three"):
        press_box.accredit(store, gid, name, "Flaky Gazette", "press_box", None, None)
    with pytest.raises(ValidationError, match="at or after puck drop"):
        press_box.mark_no_shows(store, gid, datetime(2027, 1, 16, 18, 59, tzinfo=UTC))
    marked = press_box.mark_no_shows(store, gid, datetime(2027, 1, 16, 19, 0, tzinfo=UTC))
    assert len(marked) == 3
    summary = press_box.press_summary(store, JAN, FEB)
    assert summary["no_shows"] == 3
    assert summary["outlets_flagged"] == ["Flaky Gazette"]
    assert summary["bib_charges_cents"] == 2500
    assert summary["bibs_out"] == 0
    assert summary["collected"] == 1
