"""Photography club: crop factors, outing fees, judging, prints (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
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
    run_cli_surface(
        ctx_factory,
        "photography club",
        [
            viewer(
                photo.photo_catalogue,
                {},
                save="catalogue",
                checks=(("contains:categories", "landscape"),),
            ),
            manager(
                photo.photo_camera_add,
                {
                    "code": "CAM-9",
                    "make": "Canon",
                    "model": "EOS R6",
                    "sensor": "full_frame",
                    "mount": "rf",
                    "crop_tenths": "10",
                    "megapixels": "24",
                },
                save="camera",
            ),
            manager(
                photo.photo_lens_add,
                {
                    "code": "LENS-9",
                    "camera_id": ref("camera"),
                    "mount": "rf",
                    "focal_mm": "50",
                    "aperture_tenths": "18",
                    "weight_grams": "300",
                },
                save="lens",
                checks=(("focal_mm", 50),),
            ),
            operator(
                photo.photo_camera_loan,
                {"camera_id": ref("camera")},
                checks=(("status", "on_loan"),),
            ),
            operator(
                photo.photo_camera_return,
                {"camera_id": ref("camera")},
                checks=(("status", "available"),),
            ),
            manager(
                photo.photo_member_add,
                {
                    "name": "Member Mia",
                    "email": "mia@example.org",
                    "tier": "student",
                    "joined_at": "2026-09-01T09:00:00Z",
                },
                save="member",
            ),
            manager(
                photo.photo_outing_add,
                {
                    "title": "Dawn Harbour",
                    "starts_at": "2027-02-06T06:00:00Z",
                    "ends_at": "2027-02-06T10:00:00Z",
                    "location": "North Pier",
                    "capacity": "10",
                    "fee_cents": "1200",
                },
                save="outing",
            ),
            operator(
                photo.photo_book,
                {"outing_id": ref("outing"), "member_id": ref("member")},
                save="booking",
                checks=(("fee_cents", 600),),
            ),
            operator(
                photo.photo_booking_checkin,
                {"booking_id": ref("booking")},
                save="checked",
                checks=(("status", "checked_in"),),
            ),
            operator(
                photo.photo_entry_submit,
                {
                    "member_id": ref("member"),
                    "title": "Harbour Light",
                    "category": "landscape",
                    "submitted_at": "2027-01-10T09:00:00Z",
                },
                save="entry",
            ),
            operator(
                photo.photo_entry_judge,
                {
                    "entry_id": ref("entry"),
                    "judge_name": "Judge Jo",
                    "judged_at": "2027-01-15T09:00:00Z",
                    "composition": "9",
                    "technical": "8",
                    "impact": "10",
                },
                save="judged",
                checks=(("score_bp", 9000),),
            ),
            operator(
                photo.photo_print_order,
                {
                    "entry_id": ref("entry"),
                    "ordered_at": "2027-01-20T09:00:00Z",
                    "width_mm": "300",
                    "height_mm": "200",
                    "paper": "lustre",
                },
                save="ordered",
                checks=(("cost_cents", 108),),
            ),
            operator(
                photo.photo_print_collect,
                {"print_id": ref("ordered")},
                checks=(("status", "collected"),),
            ),
            manager(photo.photo_cameras, {"sensor": "full_frame"}, checks=(("len", 1),)),
            manager(photo.photo_lenses, {"camera_id": ref("camera")}, checks=(("len", 1),)),
            manager(photo.photo_members, {"tier": "student"}, checks=(("len", 1),)),
            manager(photo.photo_outings, {"status": "scheduled"}, checks=(("len", 1),)),
            manager(photo.photo_bookings, {"outing_id": ref("outing")}, checks=(("len", 1),)),
            manager(photo.photo_entries, {"category": "landscape"}, checks=(("len", 1),)),
            manager(photo.photo_prints, {"paper": "lustre"}, checks=(("len", 1),)),
            manager(
                photo.photo_outings_due,
                {"at": "2027-01-01T09:00:00Z", "within_days": "90"},
                save="due",
                checks=(("len", 1),),
            ),
            manager(
                photo.photo_member_position,
                {"member_id": ref("member")},
                save="member_pos",
                checks=(("best_score_bp", 9000),),
            ),
            manager(
                photo.photo_outing_position,
                {"outing_id": ref("outing")},
                save="outing_pos",
                checks=(("checked_in", 1),),
            ),
            manager(
                photo.photo_leaderboard,
                {"category": "landscape", "limit": "5"},
                save="board",
                checks=(("0.score_bp", 9000),),
            ),
            manager(
                photo.photo_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
                save="summary",
                checks=(("entries", 1),),
            ),
            viewer(
                photo.photo_quote,
                {
                    "focal_mm": "50",
                    "sensor": "aps_c",
                    "aperture_tenths": "80",
                    "width_mm": "300",
                    "height_mm": "200",
                },
                save="quote",
                checks=(("effective_focal_mm", 75),),
            ),
            manager(
                photo.photo_member_add,
                {
                    "name": "Second Sue",
                    "email": "sue@example.org",
                    "tier": "member",
                    "joined_at": "2026-09-01T09:00:00Z",
                },
                save="second",
            ),
            operator(
                photo.photo_book,
                {"outing_id": ref("outing"), "member_id": ref("second")},
                save="spare",
            ),
            operator(
                photo.photo_booking_cancel,
                {"booking_id": ref("spare")},
                save="cancelled",
                checks=(("status", "cancelled"),),
            ),
        ],
    )
