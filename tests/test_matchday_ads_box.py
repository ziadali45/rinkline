"""In-ice ads and penalty box: zone capacity, price, release rules.

Areas are tenths of a square metre, money is exact cents, and a
release is lawful only for the reason the rulebook names; each
boundary is asserted with the number that decides it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import in_ice_ads, penalty_box
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def logo(ctx: Ctx, sponsor: str = "Bakery", zone: str = "centre_ice") -> Record:
    row: Record = in_ice_ads.install(
        ctx("manager"),
        {
            "sponsor_name": sponsor,
            "zone": zone,
            "area_tenths_sqm": "25",
            "months": "4",
            "build_thickness_mm": "30",
            "depth_mm": "12",
            "installed_at": "2027-01-05T08:00:00Z",
        },
    )
    return row


def box(ctx: Ctx, seats: str = "2") -> Record:
    return penalty_box.add_box(
        ctx("manager"), {"code": "PB-1", "sheet_label": "Main", "seats": seats}
    )


def serve(store: Store, box_id: int, player: str, minutes: int, starts: str) -> Record:
    return penalty_box.serve_penalty(store, box_id, player, "Reds", "tripping", minutes, starts)


def test_logo_price_and_zone_capacity(ctx_factory: Ctx) -> None:
    assert in_ice_ads.logo_price_cents(25, 4) == 90_000
    assert in_ice_ads.zone_capacity("centre_ice") == 1
    assert in_ice_ads.zone_capacity("neutral_zone") == 6
    with pytest.raises(ValidationError, match="zone must be one of"):
        in_ice_ads.zone_capacity("roof")
    with pytest.raises(ValidationError, match="months must be 1-24"):
        in_ice_ads.logo_price_cents(25, 25)
    row = logo(ctx_factory)
    assert row["price_cents"] == 90_000
    assert row["zone_capacity"] == 1
    assert row["status"] == "installed"
    with pytest.raises(ConflictError, match="already holds 1 logos"):
        logo(ctx_factory, sponsor="Garage")
    other = logo(ctx_factory, sponsor="Garage", zone="blue_line")
    assert other["zone"] == "blue_line"


def test_logo_build_seal_inspect_and_melt_out(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="under the 25 mm minimum"):
        in_ice_ads.install_logo(
            store, "Thin Co", "goal_crease", 10, 2, 24, 8, "2027-01-05T08:00:00Z"
        )
    row = logo(ctx_factory)
    with pytest.raises(ValidationError, match="at least 3 flood layers"):
        in_ice_ads.seal(
            ctx_factory("operator"),
            {
                "logo_id": str(row["id"]),
                "sealed_at": "2027-01-05T12:00:00Z",
                "layers": "2",
                "flood_litres": "900",
                "operator_name": "operator-one",
            },
        )
    with pytest.raises(ConflictError, match="only a sealed logo melts out"):
        in_ice_ads.remove_logo(store, int(row["id"]), "2027-03-01T08:00:00Z", "faded")
    sealed = in_ice_ads.seal_logo(
        store, int(row["id"]), "2027-01-05T12:00:00Z", 3, 1400, "operator-one"
    )
    assert sealed["logo_status"] == "sealed"
    assert store.get("in_ice_logos", int(row["id"]))["seal_layers"] == 3
    seen = in_ice_ads.inspect(
        ctx_factory("operator"),
        {
            "logo_id": str(row["id"]),
            "inspected_at": "2027-02-01T09:00:00Z",
            "clarity_pct": "72",
            "inspector_name": "operator-one",
        },
    )
    assert seen["readable"] is True
    removed = in_ice_ads.remove(
        ctx_factory("manager"),
        {"id": str(row["id"]), "removed_at": "2027-03-01T08:00:00Z", "condition": "faded"},
    )
    assert removed["status"] == "removed"
    assert removed["removal_condition"] == "faded"
    report = in_ice_ads.ice_ads_summary(store, JAN, MAR)
    assert report["installed"] == 1
    assert report["contract_value_cents"] == 90_000
    assert report["seal_events"] == 1
    assert report["flood_litres"] == 1400
    assert report["inspections"] == 1
    assert report["removed"] == 1
    for command in ("iceads install", "iceads remove", "iceads summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "iceads logos")
    require_permission(ctx_factory("operator").actor, "iceads seal")


def test_penalty_lengths_and_due_time_are_rulebook_exact() -> None:
    assert penalty_box.release_due("2027-01-10T19:04:00Z", 2) == "2027-01-10T19:06:00Z"
    assert penalty_box.release_due("2027-01-10T19:04:00Z", 10) == "2027-01-10T19:14:00Z"
    assert penalty_box.is_minor(4) is True
    assert penalty_box.is_minor(5) is False
    with pytest.raises(ValidationError, match="penalty minutes must be one of"):
        penalty_box.release_due("2027-01-10T19:04:00Z", 3)
    assert penalty_box.clock_drift_ok(2) is True
    assert penalty_box.clock_drift_ok(-3) is False


def test_box_capacity_and_seated_list(ctx_factory: Ctx, store: Store) -> None:
    row = box(ctx_factory)
    first = serve(store, int(row["id"]), "Sam", 2, "2027-01-10T19:04:00Z")
    assert first["release_due_at"] == "2027-01-10T19:06:00Z"
    assert first["minor"] is True
    serve(store, int(row["id"]), "Jo", 5, "2027-01-10T19:05:00Z")
    with pytest.raises(ConflictError, match="is full"):
        serve(store, int(row["id"]), "Kim", 2, "2027-01-10T19:05:30Z")
    seated = penalty_box.seated_now(store, datetime(2027, 1, 10, 19, 5, 30, tzinfo=UTC))
    assert [item["player_name"] for item in seated] == ["Sam", "Jo"]
    assert seated[0]["seconds_left"] == 30
    later = serve(store, int(row["id"]), "Kim", 2, "2027-01-10T19:07:00Z")
    assert later["status"] == "serving"


def test_release_reasons_minor_major_and_lateness(ctx_factory: Ctx, store: Store) -> None:
    row = box(ctx_factory, seats="4")
    minor = serve(store, int(row["id"]), "Sam", 2, "2027-01-10T19:04:00Z")
    with pytest.raises(ConflictError, match="only a minor"):
        penalty_box.release_player(store, int(minor["id"]), "2027-01-10T19:05:00Z", "served")
    freed = penalty_box.release(
        ctx_factory("operator"),
        {"id": str(minor["id"]), "released_at": "2027-01-10T19:05:00Z", "reason": "powerplay_goal"},
    )
    assert freed["status"] == "released"
    assert freed["early_seconds"] == 60
    assert freed["late_seconds"] == 0
    major = serve(store, int(row["id"]), "Jo", 5, "2027-01-10T19:10:00Z")
    with pytest.raises(ConflictError, match="only a minor"):
        penalty_box.release_player(
            store, int(major["id"]), "2027-01-10T19:12:00Z", "powerplay_goal"
        )
    late = penalty_box.release_player(store, int(major["id"]), "2027-01-10T19:15:45Z", "served")
    assert late["late_seconds"] == 45
    with pytest.raises(ValidationError, match="release reason must be one of"):
        penalty_box.release_player(store, int(major["id"]), "2027-01-10T19:16:00Z", "bored")
    check = penalty_box.clock_check(
        ctx_factory("operator"),
        {
            "box_id": str(row["id"]),
            "checked_at": "2027-01-10T18:00:00Z",
            "drift_seconds": "3",
            "checker_name": "operator-one",
        },
    )
    assert check["passed"] == 0
    report = penalty_box.penalty_summary(store, JAN, MAR)
    assert report["servings"] == 2
    assert report["penalty_minutes"] == 7
    assert report["by_offence"]["tripping"] == 2
    assert report["early_powerplay_releases"] == 1
    assert report["late_seconds_total"] == 45
    assert report["clock_checks_failed"] == 1
    for command in ("penalty-box seated", "penalty-box servings", "penalty-box summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "penalty-box boxes")
    require_permission(ctx_factory("operator").actor, "penalty-box serve")
