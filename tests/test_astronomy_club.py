"""Astronomy club: optics, go/no-go, observations, loans."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import astronomy_club as astro
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _telescope(store: Store, code: str = "SCOPE-1") -> Record:
    return store.create(
        "astro_telescopes",
        {
            "code": code,
            "kind": "dobsonian",
            "aperture_mm": 200,
            "focal_mm": 1_200,
            "serviced_at": "2026-02-01T09:00:00Z",
        },
    )


def _observer(store: Store, email: str = "observer@example.org") -> Record:
    return store.create(
        "astro_observers",
        {"name": "Observer Ola", "email": email, "joined_at": "2026-01-01T19:00:00Z"},
    )


def _night(store: Store) -> Record:
    return astro.schedule_night(
        store,
        "Dark sky night",
        "Hilltop",
        "2027-01-15T20:00:00Z",
        "2027-01-16T02:00:00Z",
        5,
        2_000,
        3_000,
        15,
    )


def test_optics_limiting_magnitude_go_and_fees_exact() -> None:
    assert astro.magnification(1_200, 10) == 120
    assert astro.exit_pupil_tenths_mm(200, 120) == 16
    assert astro.max_useful_magnification(200) == 400
    assert astro.limiting_magnitude_tenths(100, 5) == 120
    assert astro.limiting_magnitude_tenths(200, 5) == 135
    assert astro.limiting_magnitude_tenths(200, 7) == 125
    assert astro.limiting_magnitude_tenths(400, 3) == 160
    assert astro.night_go(4_000, 8_500, 40) is True
    assert astro.night_go(4_001, 0, 0) is False
    assert astro.night_go(0, 0, 41) is False
    assert astro.loan_fee_cents(3, 200) == 2_700
    assert astro.loan_fee_cents(2, 100) == 1_000
    assert astro.seeing_class(15) == "excellent"
    assert astro.seeing_class(41) == "poor"
    quote = astro.quote_astronomy(200, 1_200, 10, 5)
    assert quote["magnification"] == 120
    assert quote["limiting_magnitude_tenths"] == 135
    with pytest.raises(ValidationError, match="bortle"):
        astro.limiting_magnitude_tenths(200, 10)


def test_observation_computed_and_faint_object_refused(store: Store) -> None:
    night = _night(store)
    assert night["go"] == 1
    telescope = _telescope(store)
    eyepiece = store.create(
        "astro_eyepieces", {"code": "EP-10", "focal_mm": 10, "field_degrees": 68}
    )
    observer = _observer(store)
    row = astro.record_observation(
        store,
        int(night["id"]),
        int(telescope["id"]),
        int(eyepiece["id"]),
        int(observer["id"]),
        "M42 Orion Nebula",
        "nebula",
        40,
        20,
        "2027-01-15T22:00:00Z",
    )
    assert row["magnification"] == 120
    assert row["exit_pupil_tenths_mm"] == 16
    assert row["seeing_class"] == "good"
    with pytest.raises(ValidationError, match="past this glass"):
        astro.record_observation(
            store,
            int(night["id"]),
            int(telescope["id"]),
            int(eyepiece["id"]),
            int(observer["id"]),
            "Faint galaxy",
            "galaxy",
            140,
            20,
            "2027-01-15T23:00:00Z",
        )
    position = astro.night_position(store, int(night["id"]))
    assert position["observations"] == 1
    assert position["faintest_magnitude_tenths"] == 40
    assert position["observations_by_kind"]["nebula"] == 1


def test_loan_return_lateness_and_due(store: Store) -> None:
    telescope = _telescope(store)
    observer = _observer(store)
    loan = astro.loan_telescope(
        store,
        int(telescope["id"]),
        int(observer["id"]),
        "2027-01-10T19:00:00Z",
        "2027-01-13T19:00:00Z",
    )
    assert loan["nights"] == 3
    assert loan["fee_cents"] == 2_700
    assert store.get("astro_telescopes", int(telescope["id"]))["status"] == "on_loan"
    with pytest.raises(ConflictError, match="is on_loan"):
        astro.loan_telescope(
            store,
            int(telescope["id"]),
            int(observer["id"]),
            "2027-01-11T19:00:00Z",
            "2027-01-12T19:00:00Z",
        )
    returned = astro.return_telescope(store, int(loan["id"]), "2027-01-15T19:00:00Z")
    assert returned["days_late"] == 2
    assert store.get("astro_telescopes", int(telescope["id"]))["status"] == "available"
    due = astro.telescopes_due(store, datetime(2027, 1, 15, tzinfo=UTC), 30)
    assert [row["code"] for row in due] == ["SCOPE-1"]
    summary = astro.astronomy_summary(store, JAN, FEB)
    assert summary["loan_fees_cents"] == 2_700
    assert summary["telescopes_available"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "astronomy quote")
    require_permission(ctx_factory("operator").actor, "astronomy observation-record")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "astronomy observers")
    require_permission(ctx_factory("manager").actor, "astronomy summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = astro.astro_catalogue(ctx_factory("viewer"), {})
    assert "dobsonian" in catalogue["telescope_kinds"]
    night = astro.astro_night_add(
        manager,
        {
            "title": "Dark sky night",
            "site_label": "Hilltop",
            "starts_at": "2027-01-15T20:00:00Z",
            "ends_at": "2027-01-16T02:00:00Z",
            "bortle": "5",
            "cloud_bp": "9000",
            "moon_bp": "3000",
            "wind_kmh": "15",
        },
    )
    assert night["go"] == 0


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "astronomy club",
        [
            manager(
                astro.astro_telescope_add,
                {
                    "code": "SCOPE-2",
                    "kind": "dobsonian",
                    "aperture_mm": "200",
                    "focal_mm": "1200",
                    "serviced_at": "2026-02-01T09:00:00Z",
                },
                save="telescope",
            ),
            manager(
                astro.astro_eyepiece_add,
                {"code": "EP-10", "focal_mm": "10", "field_degrees": "68"},
                save="eyepiece",
            ),
            manager(
                astro.astro_observer_add,
                {
                    "name": "Observer Ola",
                    "email": "ola@example.org",
                    "joined_at": "2026-01-01T19:00:00Z",
                },
                save="observer",
            ),
            manager(
                astro.astro_night_add,
                {
                    "title": "Dark sky night",
                    "site_label": "Hilltop",
                    "starts_at": "2027-01-15T20:00:00Z",
                    "ends_at": "2027-01-16T02:00:00Z",
                    "bortle": "5",
                    "cloud_bp": "2000",
                    "moon_bp": "3000",
                    "wind_kmh": "15",
                },
                save="night",
                checks=(("go", 1),),
            ),
            operator(
                astro.astro_night_held,
                {"id": ref("night")},
                save="held",
                checks=(("status", "held"),),
            ),
            operator(
                astro.astro_observation_record,
                {
                    "night_id": ref("night"),
                    "telescope_id": ref("telescope"),
                    "eyepiece_id": ref("eyepiece"),
                    "observer_id": ref("observer"),
                    "object_name": "M42 Orion Nebula",
                    "object_kind": "nebula",
                    "magnitude_tenths": "40",
                    "seeing_tenths": "20",
                    "observed_at": "2027-01-15T22:00:00Z",
                },
                save="observation",
                checks=(("magnification", 120),),
            ),
            manager(
                astro.astro_loan,
                {
                    "telescope_id": ref("telescope"),
                    "observer_id": ref("observer"),
                    "starts_at": "2027-01-20T19:00:00Z",
                    "due_at": "2027-01-23T19:00:00Z",
                },
                save="loan",
                checks=(("fee_cents", 2700),),
            ),
            operator(
                astro.astro_loan_return,
                {"loan_id": ref("loan"), "returned_at": "2027-01-23T19:00:00Z"},
                save="returned",
                checks=(("days_late", 0),),
            ),
            manager(astro.astro_telescopes, {"kind": "dobsonian"}, checks=(("len", 1),)),
            manager(astro.astro_eyepieces, {}, checks=(("len", 1),)),
            manager(astro.astro_observers, {}, checks=(("len", 1),)),
            manager(astro.astro_nights, {"status": "held"}, checks=(("len", 1),)),
            manager(astro.astro_observations, {"object_kind": "nebula"}, checks=(("len", 1),)),
            manager(astro.astro_loans, {"status": "returned"}, checks=(("len", 1),)),
            manager(
                astro.astro_telescopes_due,
                {"at": "2027-01-15T00:00:00Z", "within_days": "30"},
                save="due",
                checks=(("len", 1),),
            ),
            manager(
                astro.astro_position,
                {"night_id": ref("night")},
                save="position",
                checks=(("observations", 1),),
            ),
            manager(
                astro.astro_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("observations", 1),),
            ),
            viewer(
                astro.astro_quote,
                {"aperture_mm": "200", "focal_mm": "1200", "eyepiece_mm": "10", "bortle": "5"},
                save="quote",
                checks=(("magnification", 120),),
            ),
        ],
    )


def test_optics_and_weather_edges(store: Store) -> None:
    assert astro.magnification(1_000, 25) == 40
    assert astro.magnification(1_000, 3) == 333
    assert astro.exit_pupil_tenths_mm(100, 40) == 25
    assert astro.limiting_magnitude_tenths(50, 5) == 120
    assert astro.limiting_magnitude_tenths(800, 1) == 185
    assert astro.limiting_magnitude_tenths(100, 9) == 100
    assert astro.night_go(0, 10_000, 0) is False
    assert astro.seeing_class(16) == "good"
    assert astro.seeing_class(26) == "fair"
    assert astro.seeing_class(40) == "fair"
    assert astro.loan_fee_cents(1, 149) == 500
    assert astro.loan_fee_cents(1, 150) == 900
    assert astro.loan_fee_cents(1, 250) == 1_400
    with pytest.raises(ValidationError, match="positive"):
        astro.magnification(0, 10)
    night = astro.schedule_night(
        store,
        "Clouded night",
        "Hilltop",
        "2027-01-20T20:00:00Z",
        "2027-01-21T02:00:00Z",
        6,
        9_000,
        3_000,
        15,
    )
    assert night["go"] == 0
    position = astro.night_position(store, int(night["id"]))
    assert position["observations"] == 0
    assert position["faintest_magnitude_tenths"] == 0
