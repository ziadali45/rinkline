"""Esports arena: stations, circuit cap, tournaments, prizes (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import esports_arena as esports
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store
from test_esports_arena_domain import _book, _station, _tournament

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_cancel_booking_refund_recorded(store: Store) -> None:
    station = _station(store)
    booking = _book(store, int(station["id"]))
    cancelled = esports.cancel_booking(store, int(booking["id"]), "2027-02-10T07:00:00Z")
    assert cancelled["refunded_cents"] == 900
    assert cancelled["kept_cents"] == 900


def test_tournament_entry_fee_and_pool(store: Store) -> None:
    tournament = _tournament(store)
    entry = esports.enter_tournament(
        store, int(tournament["id"]), "Player Pam", "pam@example.org", 1, "2027-02-01T09:00:00Z"
    )
    assert entry["paid_cents"] == 1_000
    assert entry["prize_pool_cents"] == 1_000
    second = esports.enter_tournament(
        store, int(tournament["id"]), "Player Pete", "pete@example.org", 2, "2027-02-01T10:00:00Z"
    )
    assert second["prize_pool_cents"] == 2_000


def test_tournament_entry_guards(store: Store) -> None:
    tournament = _tournament(store, max_players=2)
    esports.enter_tournament(
        store, int(tournament["id"]), "Player Pam", "pam@example.org", 1, "2027-02-01T09:00:00Z"
    )
    with pytest.raises(ConflictError, match="already entered"):
        esports.enter_tournament(
            store,
            int(tournament["id"]),
            "Pam Again",
            "pam@example.org",
            2,
            "2027-02-01T10:00:00Z",
        )
    with pytest.raises(ConflictError, match="seed 1 is already taken"):
        esports.enter_tournament(
            store,
            int(tournament["id"]),
            "Player Pete",
            "pete@example.org",
            1,
            "2027-02-01T10:00:00Z",
        )
    esports.enter_tournament(
        store, int(tournament["id"]), "Player Pete", "pete@example.org", 2, "2027-02-01T11:00:00Z"
    )
    with pytest.raises(ConflictError, match="is full at 2 players"):
        esports.enter_tournament(
            store,
            int(tournament["id"]),
            "Player Priya",
            "priya@example.org",
            3,
            "2027-02-01T12:00:00Z",
        )


def test_entries_close_at_start(store: Store) -> None:
    tournament = _tournament(store)
    with pytest.raises(ValidationError, match="entries close"):
        esports.enter_tournament(
            store,
            int(tournament["id"]),
            "Late Lou",
            "lou@example.org",
            1,
            "2027-02-20T10:00:00Z",
        )


def test_results_prize_from_paid_pool(store: Store) -> None:
    tournament = _tournament(store)
    for seed, name in enumerate(("Pam", "Pete", "Priya", "Paul"), start=1):
        esports.enter_tournament(
            store,
            int(tournament["id"]),
            f"Player {name}",
            f"{name.lower()}@example.org",
            seed,
            "2027-02-01T09:00:00Z",
        )
    store.transition("esports_tournaments", int(tournament["id"]), "running")
    first = esports.record_result(
        store, int(tournament["id"]), "Player Pam", 1, "2027-02-20T15:00:00Z"
    )
    assert first["prize_cents"] == 2_000
    assert first["prize_pool_cents"] == 4_000
    second = esports.record_result(
        store, int(tournament["id"]), "Player Pete", 2, "2027-02-20T15:05:00Z"
    )
    assert second["prize_cents"] == 1_200
    with pytest.raises(ConflictError, match="place 1 is already recorded"):
        esports.record_result(
            store, int(tournament["id"]), "Player Priya", 1, "2027-02-20T15:10:00Z"
        )
    with pytest.raises(ConflictError, match="already has a recorded place"):
        esports.record_result(store, int(tournament["id"]), "Player Pam", 3, "2027-02-20T15:10:00Z")


def test_result_needs_running_tournament(store: Store) -> None:
    tournament = _tournament(store)
    esports.enter_tournament(
        store, int(tournament["id"]), "Player Pam", "pam@example.org", 1, "2027-02-01T09:00:00Z"
    )
    with pytest.raises(ConflictError, match="is open"):
        esports.record_result(store, int(tournament["id"]), "Player Pam", 1, "2027-02-20T15:00:00Z")


def test_positions_and_summary(store: Store) -> None:
    station = _station(store)
    _book(store, int(station["id"]))
    tournament = _tournament(store)
    esports.enter_tournament(
        store, int(tournament["id"]), "Player Pam", "pam@example.org", 1, "2027-02-01T09:00:00Z"
    )
    esports.enter_tournament(
        store, int(tournament["id"]), "Player Pete", "pete@example.org", 2, "2027-02-01T10:00:00Z"
    )
    store.transition("esports_tournaments", int(tournament["id"]), "running")
    esports.record_result(store, int(tournament["id"]), "Player Pam", 1, "2027-02-20T15:00:00Z")
    position = esports.tournament_position(store, int(tournament["id"]))
    assert position["entries"] == 2
    assert position["places_left"] == 2
    assert position["prize_pool_cents"] == 2_000
    assert position["prizes_paid_cents"] == 1_000
    assert position["pool_remaining_cents"] == 1_000
    station_row = esports.station_position(store, int(station["id"]))
    assert station_row["minutes_booked"] == 90
    assert station_row["fees_cents"] == 1_800
    summary = esports.esports_summary(store, JAN, MAR)
    assert summary["bookings"] == 1
    assert summary["entries"] == 2
    assert summary["entry_cents"] == 2_000
    assert summary["prizes_paid_cents"] == 1_000


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    station = _station(store)
    booked = esports.book(
        ctx_factory("manager"),
        {
            "station_id": str(station["id"]),
            "player_name": "Player Pam",
            "player_email": "pam@example.org",
            "starts_at": "2027-02-10T10:00:00Z",
            "ends_at": "2027-02-10T11:00:00Z",
            "youngest_age": "14",
            "booked_at": "2027-02-01T09:00:00Z",
        },
    )
    checked = esports.check_in(ctx_factory("operator"), {"id": str(booked["id"])})
    assert checked["status"] == "checked_in"
    catalogue = esports.catalogue(ctx_factory("viewer"), {})
    assert catalogue["circuit_cap_watts"] == 7_200
    for command in ("esports bookings", "esports entries", "esports summary", "esports result"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("esports catalogue", "esports quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("esports check-in", "esports complete"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_player_history_bookings_and_entries(store: Store) -> None:
    station = _station(store)
    _book(store, int(station["id"]))
    tournament = _tournament(store)
    esports.enter_tournament(
        store, int(tournament["id"]), "Player Pam", "pam@example.org", 1, "2027-02-01T09:00:00Z"
    )
    rows = esports.player_history(store, "PAM@example.org")
    assert [row["kind"] for row in rows] == ["tournament", "station"]
    assert rows[1]["minutes"] == 90
    assert esports.player_history(store, "nobody@example.org") == []
