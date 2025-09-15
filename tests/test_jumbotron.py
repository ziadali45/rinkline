"""Jumbotron: fallout of pixels, sponsor cap, faults, readings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from rinkline import jumbotron as jb
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _board(
    store: Store, label: str = "Main board", calibrated: str = "2027-01-01T09:00:00Z"
) -> Record:
    return store.create(
        "jumbotron_boards",
        {
            "label": label,
            "width_px": 1_920,
            "height_px": 1_080,
            "pitch_tenths_mm": 39,
            "brightness_nits": 4_500,
            "power_watts": 12_000,
            "calibrated_at": calibrated,
        },
    )


def _show(store: Store, board_id: int, starts: str = "2027-02-01T19:00:00Z") -> Record:
    return store.create(
        "jumbotron_shows",
        {
            "board_id": board_id,
            "title": "Match night",
            "starts_at": starts,
            "ends_at": format_ts(parse_ts(starts) + timedelta(hours=2)),
        },
    )


def test_pixel_and_dead_share_maths() -> None:
    assert jb.panel_pixels(1_920, 1_080) == 2_073_600
    assert jb.dead_pixel_basis_points(0, 2_073_600) == 0
    assert jb.dead_pixel_basis_points(10_368, 2_073_600) == 50
    assert jb.dead_pixel_basis_points(20_736, 2_073_600) == 100
    with pytest.raises(ValidationError, match="inside the panel"):
        jb.dead_pixel_basis_points(10, 5)


def test_watts_from_kw_refuses_fractions() -> None:
    assert jb.watts_from_kw(Decimal("12")) == 12_000
    assert jb.watts_from_kw(Decimal("0.5")) == 500
    with pytest.raises(ValidationError, match="whole number of watts"):
        jb.watts_from_kw(Decimal("0.0005"))


def test_sponsor_cap_and_spot_price() -> None:
    assert jb.sponsor_seconds_cap(7_200) == 1_800
    assert jb.spot_price_cents(250, 30) == 7_500
    with pytest.raises(ValidationError, match="1-120 seconds"):
        jb.spot_price_cents(250, 121)
    quote = jb.quote_spot(250, 30, 7_200)
    assert quote["price_cents"] == 7_500
    assert quote["within_cap"] is True


def test_calibration_valid_until_exact() -> None:
    assert jb.calibration_valid_until("2027-01-01T09:00:00Z") == "2027-06-30T09:00:00Z"


def test_board_brightness_band(store: Store) -> None:
    with pytest.raises(ValidationError, match="brightness_nits must be 800-6000"):
        store.create(
            "jumbotron_boards",
            {
                "label": "Dim board",
                "width_px": 640,
                "height_px": 360,
                "pitch_tenths_mm": 60,
                "brightness_nits": 400,
                "power_watts": 2_000,
                "calibrated_at": "2027-01-01T09:00:00Z",
            },
        )


def test_show_past_calibration_refused(store: Store) -> None:
    board = _board(store, calibrated="2026-01-01T09:00:00Z")
    with pytest.raises(ConflictError, match="calibration lapses"):
        _show(store, int(board["id"]))


def test_one_show_per_board_at_a_time(store: Store) -> None:
    board = _board(store)
    _show(store, int(board["id"]))
    with pytest.raises(ConflictError, match="already plays show"):
        _show(store, int(board["id"]), starts="2027-02-01T20:00:00Z")
    later = _show(store, int(board["id"]), starts="2027-02-01T21:00:00Z")
    assert later["status"] == "scheduled"


def test_sponsor_cap_enforced_in_transaction(store: Store) -> None:
    board = _board(store)
    # A ten-minute show caps sponsor spots at 150 seconds.
    show = store.create(
        "jumbotron_shows",
        {
            "board_id": board["id"],
            "title": "Short show",
            "starts_at": "2027-02-01T19:00:00Z",
            "ends_at": "2027-02-01T19:10:00Z",
        },
    )
    spot = jb.book_spot(store, int(show["id"]), "sponsor", "Bank", "bank@example.org", 120, 250)
    assert spot["price_cents"] == 30_000
    assert spot["sponsor_seconds_used"] == 120
    with pytest.raises(ConflictError, match="cap for this show is 150"):
        jb.book_spot(store, int(show["id"]), "sponsor", "Bank", "bank@example.org", 60, 250)
    notice = jb.book_spot(store, int(show["id"]), "notice", "", "", 60, 100)
    assert notice["price_cents"] == 6_000


def test_dead_pixel_fault_sidelines_board(store: Store) -> None:
    board = _board(store)
    small = jb.report_fault(
        store, int(board["id"]), "dead_pixels", 1_000, "2027-02-01T18:00:00Z", "Tech Tom"
    )
    assert small["sidelines_board"] == 0
    assert store.get("jumbotron_boards", int(board["id"]))["status"] == "in_service"
    big = jb.report_fault(
        store, int(board["id"]), "dead_pixels", 30_000, "2027-02-01T18:30:00Z", "Tech Tom"
    )
    assert big["dead_pixel_basis_points"] == 144
    assert big["sidelines_board"] == 1
    assert store.get("jumbotron_boards", int(board["id"]))["status"] == "out_of_service"


def test_reading_verdict_against_rating(store: Store) -> None:
    board = _board(store)
    good = jb.record_reading(store, int(board["id"]), "2027-02-01T18:00:00Z", 4_000, "Tech Tom")
    assert good["passed"] == 1
    dim = jb.record_reading(store, int(board["id"]), "2027-02-01T18:05:00Z", 500, "Tech Tom")
    assert dim["passed"] == 0
    with pytest.raises(ValidationError, match="passed must be the computed 0"):
        store.create(
            "jumbotron_readings",
            {
                "board_id": board["id"],
                "read_at": "2027-02-01T18:10:00Z",
                "brightness_nits": 500,
                "passed": 1,
                "reader_name": "Tech Tom",
            },
        )


def test_calibration_due_list(store: Store) -> None:
    _board(store, label="Old board", calibrated="2026-01-01T09:00:00Z")
    _board(store, label="Fresh board", calibrated="2027-01-01T09:00:00Z")
    due = jb.calibration_due_list(store, datetime(2027, 2, 1, tzinfo=UTC))
    assert [row["label"] for row in due] == ["Old board"]
    assert due[0]["days_overdue"] == 215


def test_position_and_summary_exact(store: Store) -> None:
    board = _board(store)
    show = _show(store, int(board["id"]))
    jb.book_spot(store, int(show["id"]), "sponsor", "Bank", "bank@example.org", 30, 250)
    jb.record_reading(store, int(board["id"]), "2027-02-01T18:00:00Z", 4_000, "Tech Tom")
    position = jb.board_position(store, int(board["id"]))
    assert position["pixels"] == 2_073_600
    assert position["sponsor_seconds"] == 30
    assert position["sponsor_cents"] == 7_500
    assert position["readings_passed"] == 1
    summary = jb.jumbotron_summary(store, JAN, MAR)
    assert summary["shows"] == 1
    assert summary["sponsor_cents"] == 7_500
    assert summary["spots_by_kind"]["sponsor"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "jumbotron quote")
    require_permission(ctx_factory("operator").actor, "jumbotron fault")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "jumbotron spots")
    require_permission(ctx_factory("manager").actor, "jumbotron summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = jb.catalogue(ctx_factory("viewer"), {})
    assert catalogue["content_kinds"][0] == "score"
    board = jb.board_add(
        manager,
        {
            "label": "Main board",
            "width_px": "1920",
            "height_px": "1080",
            "pitch_tenths_mm": "39",
            "brightness_nits": "4500",
            "power_watts": "12000",
            "calibrated_at": "2027-01-01T09:00:00Z",
        },
    )
    show = jb.show_add(
        manager,
        {
            "board_id": str(board["id"]),
            "title": "Match night",
            "starts_at": "2027-02-01T19:00:00Z",
            "ends_at": "2027-02-01T21:00:00Z",
        },
    )
    spot = jb.spot(
        manager,
        {
            "show_id": str(show["id"]),
            "kind": "sponsor",
            "sponsor_name": "Bank",
            "sponsor_email": "bank@example.org",
            "seconds": "30",
            "rate_cents_per_second": "250",
        },
    )
    assert spot["price_cents"] == 7_500
    reading = jb.reading(
        ctx_factory("operator"),
        {
            "board_id": str(board["id"]),
            "read_at": "2027-02-01T18:00:00Z",
            "brightness_nits": "4000",
        },
    )
    assert reading["passed"] == 1
    assert reading["reader_name"] == "operator-one"
    boards = jb.boards(manager, {"status": "in_service"})
    assert [row["label"] for row in boards] == ["Main board"]
    played = jb.show_play(ctx_factory("operator"), {"id": str(show["id"])})
    assert played["status"] == "played"


def test_cancelled_spot_frees_sponsor_cap(store: Store) -> None:
    board = _board(store)
    show = store.create(
        "jumbotron_shows",
        {
            "board_id": board["id"],
            "title": "Short show",
            "starts_at": "2027-02-01T19:00:00Z",
            "ends_at": "2027-02-01T19:10:00Z",
        },
    )
    spot = jb.book_spot(store, int(show["id"]), "sponsor", "Bank", "bank@example.org", 120, 250)
    store.transition("jumbotron_spots", int(spot["id"]), "cancelled")
    replacement = jb.book_spot(
        store, int(show["id"]), "sponsor", "Bank", "bank@example.org", 120, 250
    )
    assert replacement["sponsor_seconds_used"] == 120


def test_spot_on_cancelled_show_refused(store: Store) -> None:
    board = _board(store)
    show = _show(store, int(board["id"]))
    store.transition("jumbotron_shows", int(show["id"]), "cancelled")
    with pytest.raises(ConflictError, match="is cancelled"):
        jb.book_spot(store, int(show["id"]), "notice", "", "", 30, 100)


def test_fault_repair_round_trip(store: Store, ctx_factory: Ctx) -> None:
    board = _board(store)
    fault = jb.report_fault(
        store, int(board["id"]), "flicker", 0, "2027-02-01T18:00:00Z", "Tech Tom"
    )
    repaired = jb.fault_repair(ctx_factory("operator"), {"id": str(fault["id"])})
    assert repaired["status"] == "repaired"
    position = jb.board_position(store, int(board["id"]))
    assert position["faults_open"] == 0
