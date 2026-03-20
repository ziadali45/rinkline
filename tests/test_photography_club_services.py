"""Photography club: crop factors, outing fees, judging, prints (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import photography_club as photo
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError
from rinkline.store import Store
from test_photography_club_domain import _camera, _member, _outing

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_entry_cap_and_print_order_collect(store: Store) -> None:
    member = _member(store)
    entries = [
        photo.submit_entry(
            store, int(member["id"]), f"Print {index}", "macro", "2027-01-10T09:00:00Z"
        )
        for index in range(4)
    ]
    with pytest.raises(ConflictError, match="at most 4"):
        photo.submit_entry(
            store, int(member["id"]), "One Too Many", "macro", "2027-01-10T09:00:00Z"
        )
    ordered = photo.order_print(
        store, int(entries[0]["id"]), "2027-01-20T09:00:00Z", 300, 200, "lustre"
    )
    assert ordered["cost_cents"] == 108
    assert ordered["megapixels_needed"] == 9
    collected = photo.collect_print(store, int(ordered["id"]))
    assert collected["status"] == "collected"
    summary = photo.photography_summary(store, JAN, MAR)
    assert summary["entries"] == 4
    assert summary["prints"] == 1
    assert summary["print_cost_cents"] == 108
    assert summary["entries_by_category"]["macro"] == 4


def test_outings_due_and_summary_window(store: Store) -> None:
    _camera(store)
    outing = _outing(store)
    member = _member(store)
    photo.book_outing(store, int(outing["id"]), int(member["id"]))
    due = photo.outings_due(store, JAN, 60)
    assert len(due) == 1
    assert due[0]["booked"] == 1
    assert due[0]["places_left"] == 1
    assert photo.outings_due(store, JAN, 10) == []
    summary = photo.photography_summary(store, JAN, MAR)
    assert summary["outings"] == 1
    assert summary["cameras_by_sensor"]["full_frame"] == 1
    assert summary["members_by_tier"]["member"] == 1
    assert summary["bookings_by_status"]["booked"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "photography quote")
    require_permission(ctx_factory("operator").actor, "photography book")
    require_permission(ctx_factory("operator").actor, "photography entry-judge")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "photography members")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "photography leaderboard")
    require_permission(ctx_factory("manager").actor, "photography summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = photo.photo_catalogue(ctx_factory("viewer"), {})
    assert "landscape" in catalogue["categories"]
    camera = photo.photo_camera_add(
        manager,
        {
            "code": "CAM-9",
            "make": "Canon",
            "model": "EOS R6",
            "sensor": "full_frame",
            "mount": "rf",
            "crop_tenths": "10",
            "megapixels": "24",
        },
    )
    lens = photo.photo_lens_add(
        manager,
        {
            "code": "LENS-9",
            "camera_id": str(camera["id"]),
            "mount": "rf",
            "focal_mm": "50",
            "aperture_tenths": "18",
            "weight_grams": "300",
        },
    )
    assert lens["focal_mm"] == 50
    assert (
        photo.photo_camera_loan(operator, {"camera_id": str(camera["id"])})["status"] == "on_loan"
    )
    assert (
        photo.photo_camera_return(operator, {"camera_id": str(camera["id"])})["status"]
        == "available"
    )
    member = photo.photo_member_add(
        manager,
        {
            "name": "Member Mia",
            "email": "mia@example.org",
            "tier": "student",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    outing = photo.photo_outing_add(
        manager,
        {
            "title": "Dawn Harbour",
            "starts_at": "2027-02-06T06:00:00Z",
            "ends_at": "2027-02-06T10:00:00Z",
            "location": "North Pier",
            "capacity": "10",
            "fee_cents": "1200",
        },
    )
    booking = photo.photo_book(
        operator, {"outing_id": str(outing["id"]), "member_id": str(member["id"])}
    )
    assert booking["fee_cents"] == 600
    checked = photo.photo_booking_checkin(operator, {"booking_id": str(booking["id"])})
    assert checked["status"] == "checked_in"
    entry = photo.photo_entry_submit(
        operator,
        {
            "member_id": str(member["id"]),
            "title": "Harbour Light",
            "category": "landscape",
            "submitted_at": "2027-01-10T09:00:00Z",
        },
    )
    judged = photo.photo_entry_judge(
        operator,
        {
            "entry_id": str(entry["id"]),
            "judge_name": "Judge Jo",
            "judged_at": "2027-01-15T09:00:00Z",
            "composition": "9",
            "technical": "8",
            "impact": "10",
        },
    )
    assert judged["score_bp"] == 9_000
    ordered = photo.photo_print_order(
        operator,
        {
            "entry_id": str(entry["id"]),
            "ordered_at": "2027-01-20T09:00:00Z",
            "width_mm": "300",
            "height_mm": "200",
            "paper": "lustre",
        },
    )
    assert ordered["cost_cents"] == 108
    assert (
        photo.photo_print_collect(operator, {"print_id": str(ordered["id"])})["status"]
        == "collected"
    )
    assert len(photo.photo_cameras(manager, {"sensor": "full_frame"})) == 1
    assert len(photo.photo_lenses(manager, {"camera_id": str(camera["id"])})) == 1
    assert len(photo.photo_members(manager, {"tier": "student"})) == 1
    assert len(photo.photo_outings(manager, {"status": "scheduled"})) == 1
    assert len(photo.photo_bookings(manager, {"outing_id": str(outing["id"])})) == 1
    assert len(photo.photo_entries(manager, {"category": "landscape"})) == 1
    assert len(photo.photo_prints(manager, {"paper": "lustre"})) == 1
    due = photo.photo_outings_due(manager, {"at": "2027-01-01T09:00:00Z", "within_days": "90"})
    assert len(due) == 1
    member_pos = photo.photo_member_position(manager, {"member_id": str(member["id"])})
    assert member_pos["best_score_bp"] == 9_000
    outing_pos = photo.photo_outing_position(manager, {"outing_id": str(outing["id"])})
    assert outing_pos["checked_in"] == 1
    board = photo.photo_leaderboard(manager, {"category": "landscape", "limit": "5"})
    assert board[0]["score_bp"] == 9_000
    summary = photo.photo_summary_cmd(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["entries"] == 1
    quote = photo.photo_quote(
        ctx_factory("viewer"),
        {
            "focal_mm": "50",
            "sensor": "aps_c",
            "aperture_tenths": "80",
            "width_mm": "300",
            "height_mm": "200",
        },
    )
    assert quote["effective_focal_mm"] == 75
    second = photo.photo_member_add(
        manager,
        {
            "name": "Second Sue",
            "email": "sue@example.org",
            "tier": "member",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    spare = photo.photo_book(
        operator, {"outing_id": str(outing["id"]), "member_id": str(second["id"])}
    )
    cancelled = photo.photo_booking_cancel(operator, {"booking_id": str(spare["id"])})
    assert cancelled["status"] == "cancelled"
