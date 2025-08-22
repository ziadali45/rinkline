"""Cryotherapy: screening gate, exposure caps, oxygen floor."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import cryotherapy as cryo
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _chamber(store: Store, capacity: int = 2) -> Record:
    return store.create(
        "cryo_chambers",
        {
            "label": "Cold room",
            "min_temp_c": -140,
            "capacity": capacity,
            "minute_cents": 900,
        },
    )


def _screen(
    store: Store,
    email: str = "client@example.org",
    at: str = "2027-01-15T09:00:00Z",
    systolic: int = 120,
    diastolic: int = 80,
) -> Record:
    return cryo.record_screening(store, email, at, systolic, diastolic, "Screener Sue")


def _book(
    store: Store,
    chamber_id: int,
    email: str = "client@example.org",
    starts: str = "2027-02-10T10:00:00Z",
    seconds: int = 180,
    temp: int = -120,
) -> Record:
    return cryo.book_session(
        store,
        chamber_id,
        "Client Cleo",
        email,
        starts,
        seconds,
        temp,
        "2027-02-01T09:00:00Z",
    )


def test_ml_from_litres_refuses_fractions() -> None:
    assert cryo.ml_from_litres(Decimal("12.5")) == 12_500
    with pytest.raises(ValidationError, match="whole number of millilitres"):
        cryo.ml_from_litres(Decimal("0.0005"))
    with pytest.raises(ValidationError, match="must be positive"):
        cryo.ml_from_litres(Decimal("-1"))


def test_max_duration_bands_tighten_with_cold() -> None:
    assert cryo.max_duration_seconds(-70) == 360
    assert cryo.max_duration_seconds(-85) == 300
    assert cryo.max_duration_seconds(-110) == 240
    assert cryo.max_duration_seconds(-130) == 180
    assert cryo.max_duration_seconds(-160) == 180
    with pytest.raises(ValidationError, match="temp_c must sit"):
        cryo.max_duration_seconds(-40)
    with pytest.raises(ValidationError, match="temp_c must sit"):
        cryo.max_duration_seconds(-170)


def test_fee_per_started_minute() -> None:
    assert cryo.fee_cents(900, 60) == 900
    assert cryo.fee_cents(900, 61) == 1_800
    assert cryo.fee_cents(900, 180) == 2_700
    with pytest.raises(ValidationError, match="at least 30 seconds"):
        cryo.fee_cents(900, 20)


def test_refund_ladder() -> None:
    starts = "2027-02-10T10:00:00Z"
    assert cryo.refund_cents(2_700, starts, "2027-02-09T10:00:00Z") == 2_700
    assert cryo.refund_cents(2_700, starts, "2027-02-10T07:00:00Z") == 1_350
    assert cryo.refund_cents(2_700, starts, "2027-02-10T08:00:00Z") == 0


def test_screening_clears_ceilings() -> None:
    assert cryo.screening_clears(160, 100) is True
    assert cryo.screening_clears(161, 90) is False
    assert cryo.screening_clears(130, 101) is False
    with pytest.raises(ValidationError, match="implausibly low"):
        cryo.screening_clears(60, 80)


def test_nitrogen_estimate_whole_ml() -> None:
    assert cryo.nitrogen_ml(180, 1) == 2_700
    assert cryo.nitrogen_ml(61, 2) == 3_600
    with pytest.raises(ValidationError, match="must be positive"):
        cryo.nitrogen_ml(0, 1)


def test_quote_session_cap_enforced() -> None:
    quote = cryo.quote_session(900, 180, -120)
    assert quote["fee_cents"] == 2_700
    assert quote["max_duration_seconds"] == 240
    assert quote["nitrogen_ml"] == 2_700
    with pytest.raises(ValidationError, match="exceeds the 240-second cap"):
        cryo.quote_session(900, 300, -120)


def test_screening_clearance_computed(store: Store) -> None:
    cleared = _screen(store)
    assert cleared["cleared"] == 1
    assert cleared["valid_until"] == "2027-07-14T09:00:00Z"
    refused = _screen(store, email="other@example.org", systolic=180)
    assert refused["cleared"] == 0
    with pytest.raises(ValidationError, match="cleared must be the computed 0"):
        store.create(
            "cryo_screenings",
            {
                "client_email": "third@example.org",
                "screened_at": "2027-01-15T09:00:00Z",
                "systolic": 180,
                "diastolic": 90,
                "cleared": 1,
                "screener_name": "Screener Sue",
            },
        )


def test_booking_happy_path_fee_and_nitrogen(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store)
    booking = _book(store, int(chamber["id"]))
    assert booking["fee_cents"] == 2_700
    assert booking["nitrogen_ml"] == 2_700
    assert booking["chamber_label"] == "Cold room"
    assert booking["status"] == "booked"


def test_booking_without_screening_refused(store: Store) -> None:
    chamber = _chamber(store)
    with pytest.raises(ConflictError, match="no screening on file"):
        _book(store, int(chamber["id"]))


def test_failed_latest_screening_overrides_pass(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store, at="2027-01-10T09:00:00Z")
    _screen(store, at="2027-02-01T09:00:00Z", systolic=185)
    with pytest.raises(ConflictError, match="did not clear"):
        _book(store, int(chamber["id"]))


def test_lapsed_screening_refused(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store, at="2026-06-01T09:00:00Z")
    with pytest.raises(ConflictError, match="lapses after 180"):
        _book(store, int(chamber["id"]))


def test_exposure_cap_and_chamber_floor(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store)
    with pytest.raises(ValidationError, match="exceeds the 180-second cap"):
        _book(store, int(chamber["id"]), seconds=240, temp=-135)
    with pytest.raises(ValidationError, match="bottoms out at -140"):
        _book(store, int(chamber["id"]), seconds=120, temp=-150)


def test_chamber_capacity_inside_gap(store: Store) -> None:
    chamber = _chamber(store, capacity=2)
    for name in ("one", "two", "three"):
        _screen(store, email=f"{name}@example.org")
    _book(store, int(chamber["id"]), email="one@example.org")
    _book(store, int(chamber["id"]), email="two@example.org", starts="2027-02-10T10:05:00Z")
    with pytest.raises(ConflictError, match="capacity is 2"):
        _book(store, int(chamber["id"]), email="three@example.org", starts="2027-02-10T10:08:00Z")
    later = _book(
        store, int(chamber["id"]), email="three@example.org", starts="2027-02-10T10:30:00Z"
    )
    assert later["status"] == "booked"


def test_out_of_service_chamber_refuses(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store)
    store.transition("cryo_chambers", int(chamber["id"]), "out_of_service")
    with pytest.raises(ConflictError, match="is out_of_service"):
        _book(store, int(chamber["id"]))


def test_cancel_session_refund_recorded(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store)
    booking = _book(store, int(chamber["id"]))
    cancelled = cryo.cancel_session(store, int(booking["id"]), "2027-02-10T06:00:00Z")
    assert cancelled["refunded_cents"] == 1_350
    assert cancelled["kept_cents"] == 1_350


def test_oxygen_floor_verdict_computed(store: Store) -> None:
    chamber = _chamber(store)
    passed = cryo.record_oxygen_check(
        store, int(chamber["id"]), "2027-02-10T09:00:00Z", 2_090, "Checker Cleo"
    )
    assert passed["passed"] == 1
    assert passed["room_open"] is True
    failed = cryo.record_oxygen_check(
        store, int(chamber["id"]), "2027-02-10T09:30:00Z", 1_900, "Checker Cleo"
    )
    assert failed["passed"] == 0
    assert failed["room_open"] is False
    with pytest.raises(ValidationError, match="passed must be the computed 0"):
        store.create(
            "cryo_oxygen_checks",
            {
                "chamber_id": chamber["id"],
                "checked_at": "2027-02-10T09:45:00Z",
                "oxygen_basis_points": 1_900,
                "passed": 1,
                "checker_name": "Checker Cleo",
            },
        )


def test_screening_expiring_horizon(store: Store) -> None:
    _screen(store, email="soon@example.org", at="2026-08-20T09:00:00Z")
    _screen(store, email="later@example.org", at="2027-01-15T09:00:00Z")
    _screen(store, email="failed@example.org", at="2026-08-20T09:00:00Z", systolic=190)
    rows = cryo.screening_expiring(store, datetime(2027, 2, 1, 9, tzinfo=UTC), 30)
    assert len(rows) == 1
    assert rows[0]["client_email"] == "soon@example.org"
    assert rows[0]["lapses_at"] == "2027-02-16T09:00:00Z"
    assert rows[0]["days_left"] == 15
    with pytest.raises(ValidationError, match="days must be 0-365"):
        cryo.screening_expiring(store, datetime(2027, 2, 1, tzinfo=UTC), 400)


def test_chamber_position_and_summary(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store)
    booking = _book(store, int(chamber["id"]))
    store.transition("cryo_sessions", int(booking["id"]), "completed")
    store.create(
        "cryo_nitrogen",
        {
            "chamber_id": chamber["id"],
            "delivered_at": "2027-02-05T09:00:00Z",
            "volume_ml": 50_000,
            "cost_cents": 12_000,
        },
    )
    cryo.record_oxygen_check(store, int(chamber["id"]), "2027-02-10T09:00:00Z", 1_900, "Cleo")
    position = cryo.chamber_position(store, int(chamber["id"]))
    assert position["sessions"] == 1
    assert position["exposure_seconds"] == 180
    assert position["fees_cents"] == 2_700
    assert position["nitrogen_delivered_ml"] == 50_000
    assert position["nitrogen_cost_cents"] == 12_000
    assert position["oxygen_failures"] == 1
    summary = cryo.cryo_summary(store, JAN, MAR)
    assert summary["sessions"] == 1
    assert summary["screenings"] == 1
    assert summary["screenings_cleared"] == 1
    assert summary["oxygen_failures"] == 1


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    chamber = _chamber(store)
    screened = cryo.screen(
        ctx_factory("operator"),
        {
            "client_email": "client@example.org",
            "screened_at": "2027-01-15T09:00:00Z",
            "systolic": "120",
            "diastolic": "80",
            "screener_name": "Screener Sue",
        },
    )
    assert screened["cleared"] == 1
    booked = cryo.book(
        ctx_factory("manager"),
        {
            "chamber_id": str(chamber["id"]),
            "client_name": "Client Cleo",
            "client_email": "client@example.org",
            "starts_at": "2027-02-10T10:00:00Z",
            "duration_seconds": "180",
            "temp_c": "-120",
            "booked_at": "2027-02-01T09:00:00Z",
        },
    )
    completed = cryo.complete(ctx_factory("operator"), {"id": str(booked["id"])})
    assert completed["status"] == "completed"
    catalogue = cryo.catalogue(ctx_factory("viewer"), {})
    assert catalogue["min_oxygen_basis_points"] == 1_950
    for command in ("cryo sessions", "cryo summary", "cryo expiring"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("cryo catalogue", "cryo quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("cryo screen", "cryo oxygen-check", "cryo complete"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_client_history_screenings_and_sessions(store: Store) -> None:
    chamber = _chamber(store)
    _screen(store)
    _book(store, int(chamber["id"]))
    rows = cryo.client_history(store, "CLIENT@example.org")
    assert [row["kind"] for row in rows] == ["screening", "session"]
    assert rows[0]["status"] == "cleared"
    assert rows[1]["fee_cents"] == 2_700
    assert cryo.client_history(store, "nobody@example.org") == []
