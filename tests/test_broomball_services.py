"""Broomball: kit legality, fixtures, points, loans, deposits (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import broomball as bb
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store
from test_broomball_domain import _fixture, _kit, _loan, _team

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_result_points_and_team_position(store: Store) -> None:
    foxes = _team(store)
    wolves = _team(store, name="Wolves")
    first = _fixture(store, int(foxes["id"]), int(wolves["id"]))
    result = bb.record_result(store, int(first["id"]), 4, 2, "2027-01-10T20:05:00Z")
    assert result["home_points"] == 3
    assert result["away_points"] == 0
    second = _fixture(store, int(wolves["id"]), int(foxes["id"]), starts="2027-01-17T19:00:00Z")
    bb.record_result(store, int(second["id"]), 1, 1, "2027-01-17T20:05:00Z")
    position = bb.team_position(store, int(foxes["id"]))
    assert position["played"] == 2
    assert position["won"] == 1
    assert position["drawn"] == 1
    assert position["points"] == 4
    assert position["goals_for"] == 5
    assert position["goal_difference"] == 2
    with pytest.raises(ValidationError, match="before the fixture starts"):
        third = _fixture(store, int(foxes["id"]), int(wolves["id"]), starts="2027-01-24T19:00:00Z")
        bb.record_result(store, int(third["id"]), 1, 0, "2027-01-24T18:00:00Z")


def test_illegal_kit_cannot_sit_in_service(store: Store) -> None:
    with pytest.raises(ValidationError, match="not in service"):
        _kit(store, size_mm=800)
    with pytest.raises(ValidationError, match="not in service"):
        _kit(store, code="BL-1", kind="ball", size_mm=0, weight_grams=600)


def test_loan_return_late_fee_and_overdue(store: Store) -> None:
    kit = _kit(store)
    loan = _loan(store, int(kit["id"]))
    assert loan["deposit_cents"] == 2_500
    with pytest.raises(ConflictError, match="already on loan"):
        bb.loan_equipment(
            store,
            int(kit["id"]),
            "Other Ola",
            "ola@example.org",
            "2027-01-07T09:00:00Z",
            "2027-01-14T09:00:00Z",
        )
    overdue = bb.overdue_loans(store, datetime(2027, 1, 15, tzinfo=UTC))
    assert [row["id"] for row in overdue] == [loan["id"]]
    assert overdue[0]["days_overdue"] == 1
    returned = bb.return_equipment(store, int(loan["id"]), "2027-01-16T09:00:00Z")
    assert returned["late_fee_cents"] == 450
    assert returned["refunded_cents"] == 2_050


def test_loan_window_and_lost_deposit(store: Store) -> None:
    kit = _kit(store)
    with pytest.raises(ValidationError, match="at most 14 days"):
        _loan(store, int(kit["id"]), due="2027-01-25T09:00:00Z")
    loan = _loan(store, int(kit["id"]))
    lost = bb.mark_lost(store, int(loan["id"]), "2027-01-14T09:00:00Z")
    assert lost["status"] == "lost"
    assert lost["kept_cents"] == 2_500


def test_summary_aggregates_exact(store: Store) -> None:
    foxes = _team(store)
    wolves = _team(store, name="Wolves")
    fixture = _fixture(store, int(foxes["id"]), int(wolves["id"]))
    bb.record_result(store, int(fixture["id"]), 3, 2, "2027-01-10T20:05:00Z")
    kit = _kit(store)
    _loan(store, int(kit["id"]))
    summary = bb.broomball_summary(store, JAN, MAR)
    assert summary["fixtures"] == 1
    assert summary["fixtures_by_status"]["played"] == 1
    assert summary["goals"] == 5
    assert summary["deposits_cents"] == 2_500
    assert summary["loans_live"] == 1
    assert summary["equipment_by_kind"]["broom"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "broomball catalogue")
    require_permission(ctx_factory("operator").actor, "broomball result")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "broomball players")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "broomball summary")
    require_permission(ctx_factory("manager").actor, "broomball summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = bb.catalogue(ctx_factory("viewer"), {})
    assert catalogue["divisions"] == ["youth", "adult", "mixed"]
    quote = bb.quote(ctx_factory("viewer"), {"kind": "broom", "days_late": "1"})
    assert quote["refunded_cents"] == 2_350
    foxes = bb.team_add(
        manager,
        {
            "name": "Foxes",
            "captain_name": "Captain Fox",
            "captain_email": "fox@example.org",
            "division": "adult",
            "roster_size": "10",
        },
    )
    wolves = _team(store, name="Wolves")
    player = bb.player_add(
        manager,
        {
            "team_id": str(foxes["id"]),
            "player_name": "Goalie Gail",
            "position": "goalie",
            "jersey_number": "1",
            "registered_at": "2027-01-02T09:00:00Z",
        },
    )
    assert player["status"] == "active"
    fixture = bb.fixture_add(
        manager,
        {
            "home_team_id": str(foxes["id"]),
            "away_team_id": str(wolves["id"]),
            "sheet_label": "Main sheet",
            "starts_at": "2027-01-10T19:00:00Z",
            "ends_at": "2027-01-10T20:00:00Z",
        },
    )
    result = bb.result(
        ctx_factory("operator"),
        {
            "id": str(fixture["id"]),
            "home_goals": "2",
            "away_goals": "2",
            "played_at": "2027-01-10T20:05:00Z",
        },
    )
    assert result["home_points"] == 1
    kit = _kit(store)
    loan = bb.loan(
        manager,
        {
            "equipment_id": str(kit["id"]),
            "borrower_name": "Borrower Bea",
            "borrower_email": "bea@example.org",
            "loaned_at": "2027-01-06T09:00:00Z",
            "due_at": "2027-01-13T09:00:00Z",
        },
    )
    returned = bb.return_kit(
        ctx_factory("operator"),
        {"id": str(loan["id"]), "returned_at": "2027-01-13T09:00:00Z"},
    )
    assert returned["refunded_cents"] == 2_500
    teams = bb.teams(manager, {"division": "adult"})
    assert [row["name"] for row in teams] == ["Foxes", "Wolves"]


def test_withdrawn_team_and_sidelined_kit_refused(store: Store) -> None:
    foxes = _team(store)
    wolves = _team(store, name="Wolves")
    store.transition("broomball_teams", int(wolves["id"]), "withdrawn")
    with pytest.raises(ConflictError, match="is withdrawn"):
        _fixture(store, int(foxes["id"]), int(wolves["id"]))
    kit = _kit(store)
    store.transition("broomball_equipment", int(kit["id"]), "out_of_service")
    with pytest.raises(ConflictError, match="is out_of_service"):
        bb.loan_equipment(
            store,
            int(kit["id"]),
            "Borrower Bea",
            "bea@example.org",
            "2027-01-06T09:00:00Z",
            "2027-01-13T09:00:00Z",
        )
