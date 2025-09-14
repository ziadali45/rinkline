"""Fireworks: fallout bands, weather, tickets, misfire waits."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from rinkline import fireworks as fw
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _display(
    store: Store,
    calibre: int = 100,
    fallout: int = 100,
    capacity: int = 200,
    starts: str = "2027-02-05T19:00:00Z",
) -> Record:
    return store.create(
        "firework_displays",
        {
            "title": "Winter finale",
            "site_label": "North field",
            "starts_at": starts,
            "ends_at": format_ts(parse_ts(starts) + timedelta(minutes=20)),
            "firer_name": "Firer Fran",
            "licence_issued_at": "2027-01-01T09:00:00Z",
            "max_calibre_mm": calibre,
            "fallout_metres": fallout,
            "ticket_cents": 1_500,
            "capacity": capacity,
        },
    )


def _shells(store: Store, display_id: int, calibre: int = 100) -> Record:
    return store.create(
        "firework_shells",
        {
            "display_id": display_id,
            "kind": "shell",
            "calibre_mm": calibre,
            "quantity": 40,
            "nec_grams": 24_000,
            "cost_cents": 180_000,
        },
    )


def test_fallout_bands_step_with_calibre() -> None:
    assert fw.fallout_metres(25) == 50
    assert fw.fallout_metres(50) == 50
    assert fw.fallout_metres(51) == 75
    assert fw.fallout_metres(100) == 100
    assert fw.fallout_metres(150) == 150
    assert fw.fallout_metres(200) == 200
    with pytest.raises(ValidationError, match="not fired from this site"):
        fw.fallout_metres(201)


def test_wind_licence_and_misfire_exact() -> None:
    assert fw.wind_passes(30) is True
    assert fw.wind_passes(31) is False
    assert fw.licence_valid_until("2027-01-01T09:00:00Z") == "2028-01-01T09:00:00Z"
    assert fw.misfire_clear_at("2027-02-05T19:10:00Z") == "2027-02-05T19:40:00Z"
    assert fw.grams_from_kg(Decimal("24")) == 24_000
    quote = fw.quote_display(100, 20, 1_500, 4)
    assert quote["fallout_metres"] == 100
    assert quote["total_cents"] == 6_000


def test_short_fallout_line_refused(store: Store) -> None:
    with pytest.raises(ValidationError, match="at least the computed 100"):
        _display(store, fallout=80)


def test_display_duration_and_site_clash(store: Store) -> None:
    _display(store)
    with pytest.raises(ConflictError, match="already hosts display"):
        _display(store, starts="2027-02-05T19:10:00Z")
    with pytest.raises(ValidationError, match="at most 30 minutes"):
        store.create(
            "firework_displays",
            {
                "title": "Long finale",
                "site_label": "South field",
                "starts_at": "2027-02-06T19:00:00Z",
                "ends_at": "2027-02-06T19:45:00Z",
                "firer_name": "Firer Fran",
                "licence_issued_at": "2027-01-01T09:00:00Z",
                "max_calibre_mm": 75,
                "fallout_metres": 75,
                "ticket_cents": 1_500,
                "capacity": 200,
            },
        )


def test_shell_calibre_within_display_maximum(store: Store) -> None:
    display = _display(store)
    with pytest.raises(ValidationError, match="stated maximum 100"):
        _shells(store, int(display["id"]), calibre=125)


def test_confirm_needs_shells_and_passing_weather(store: Store) -> None:
    display = _display(store)
    with pytest.raises(ConflictError, match="no passing weather"):
        fw.confirm_display(store, int(display["id"]), "2027-02-05T18:00:00Z")
    windy = fw.record_weather_check(
        store, int(display["id"]), "2027-02-05T18:00:00Z", 45, "operator-one"
    )
    assert windy["passed"] == 0
    with pytest.raises(ConflictError, match="no passing weather"):
        fw.confirm_display(store, int(display["id"]), "2027-02-05T18:05:00Z")
    fw.record_weather_check(store, int(display["id"]), "2027-02-05T18:30:00Z", 20, "operator-one")
    with pytest.raises(ConflictError, match="shells loaded"):
        fw.confirm_display(store, int(display["id"]), "2027-02-05T18:35:00Z")
    _shells(store, int(display["id"]))
    confirmed = fw.confirm_display(store, int(display["id"]), "2027-02-05T18:40:00Z")
    assert confirmed["status"] == "confirmed"


def test_tickets_capacity_and_money(store: Store) -> None:
    display = _display(store, capacity=10)
    booking = fw.book_tickets(
        store, int(display["id"]), "Buyer Bea", "bea@example.org", 8, "2027-02-01T09:00:00Z"
    )
    assert booking["total_cents"] == 12_000
    assert booking["seats_left"] == 2
    with pytest.raises(ConflictError, match="capacity is 10"):
        fw.book_tickets(
            store, int(display["id"]), "Buyer Bea", "bea@example.org", 3, "2027-02-01T10:00:00Z"
        )


def test_cancel_refunds_every_live_ticket(store: Store) -> None:
    display = _display(store)
    fw.book_tickets(
        store, int(display["id"]), "Buyer Bea", "bea@example.org", 4, "2027-02-01T09:00:00Z"
    )
    fw.book_tickets(
        store, int(display["id"]), "Other Ola", "ola@example.org", 2, "2027-02-01T10:00:00Z"
    )
    cancelled = fw.cancel_display(store, int(display["id"]), "2027-02-05T12:00:00Z")
    assert cancelled["refunded_cents"] == 9_000
    position = fw.display_position(store, int(display["id"]))
    assert position["refunded_cents"] == 9_000
    assert position["seats_sold"] == 0


def test_misfire_wait_enforced(store: Store) -> None:
    display = _display(store)
    _shells(store, int(display["id"]))
    fw.record_weather_check(store, int(display["id"]), "2027-02-05T18:30:00Z", 20, "operator-one")
    fw.confirm_display(store, int(display["id"]), "2027-02-05T18:40:00Z")
    store.transition("firework_displays", int(display["id"]), "fired")
    with pytest.raises(ValidationError, match="after 30 minutes"):
        store.create(
            "firework_misfires",
            {
                "display_id": display["id"],
                "misfired_at": "2027-02-05T19:10:00Z",
                "approached_at": "2027-02-05T19:25:00Z",
                "disposal": "soaked",
                "handled_by": "Firer Fran",
            },
        )
    misfire = store.create(
        "firework_misfires",
        {
            "display_id": display["id"],
            "misfired_at": "2027-02-05T19:10:00Z",
            "approached_at": "2027-02-05T19:45:00Z",
            "disposal": "soaked",
            "handled_by": "Firer Fran",
        },
    )
    assert misfire["status"] == "recorded"


def test_position_and_summary_exact(store: Store) -> None:
    display = _display(store)
    _shells(store, int(display["id"]))
    fw.book_tickets(
        store, int(display["id"]), "Buyer Bea", "bea@example.org", 4, "2027-02-01T09:00:00Z"
    )
    position = fw.display_position(store, int(display["id"]))
    assert position["shells"] == 40
    assert position["nec_grams"] == 24_000
    assert position["takings_cents"] == 6_000
    summary = fw.fireworks_summary(store, JAN, MAR)
    assert summary["displays"] == 1
    assert summary["nec_grams"] == 24_000
    assert summary["seats_sold"] == 4
    assert summary["shells_by_kind"]["shell"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "fireworks quote")
    require_permission(ctx_factory("operator").actor, "fireworks weather-check")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "fireworks tickets")
    require_permission(ctx_factory("manager").actor, "fireworks summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = fw.catalogue(ctx_factory("viewer"), {})
    assert catalogue["wind_limit_kmh"] == 30
    display = fw.display_add(
        manager,
        {
            "title": "Winter finale",
            "site_label": "North field",
            "starts_at": "2027-02-05T19:00:00Z",
            "ends_at": "2027-02-05T19:20:00Z",
            "firer_name": "Firer Fran",
            "licence_issued_at": "2027-01-01T09:00:00Z",
            "max_calibre_mm": "100",
            "fallout_metres": "100",
            "ticket_cents": "1500",
            "capacity": "200",
        },
    )
    shell = fw.shell_add(
        manager,
        {
            "display_id": str(display["id"]),
            "kind": "cake",
            "calibre_mm": "50",
            "quantity": "10",
            "nec_grams": "6000",
            "cost_cents": "45000",
        },
    )
    assert shell["status"] == "recorded"
    check = fw.weather_check(
        ctx_factory("operator"),
        {
            "display_id": str(display["id"]),
            "checked_at": "2027-02-05T18:30:00Z",
            "wind_kmh": "20",
        },
    )
    assert check["passed"] == 1
    assert check["checker_name"] == "operator-one"
    confirmed = fw.confirm(
        manager, {"id": str(display["id"]), "confirmed_at": "2027-02-05T18:40:00Z"}
    )
    assert confirmed["status"] == "confirmed"
    fired = fw.fire(ctx_factory("operator"), {"id": str(display["id"])})
    assert fired["status"] == "fired"


def test_expired_licence_refused_at_scheduling(store: Store) -> None:
    with pytest.raises(ValidationError, match="licence lapses"):
        store.create(
            "firework_displays",
            {
                "title": "Late finale",
                "site_label": "North field",
                "starts_at": "2028-02-05T19:00:00Z",
                "ends_at": "2028-02-05T19:20:00Z",
                "firer_name": "Firer Fran",
                "licence_issued_at": "2027-01-01T09:00:00Z",
                "max_calibre_mm": 100,
                "fallout_metres": 100,
                "ticket_cents": 1_500,
                "capacity": 200,
            },
        )


def test_weather_check_after_start_refused(store: Store) -> None:
    display = _display(store)
    with pytest.raises(ValidationError, match="before the display starts"):
        fw.record_weather_check(
            store, int(display["id"]), "2027-02-05T19:05:00Z", 20, "operator-one"
        )
    assert store.count("firework_weather_checks") == 0


def test_ticket_after_start_refused(store: Store) -> None:
    display = _display(store)
    with pytest.raises(ValidationError, match="after the display starts"):
        fw.book_tickets(
            store,
            int(display["id"]),
            "Buyer Bea",
            "bea@example.org",
            2,
            "2027-02-05T19:05:00Z",
        )
