"""Choir: audition bar, attendance eligibility, balance, programme."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import choir
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _singer(store: Store, email: str, part: str = "soprano") -> Record:
    return choir.register_singer(
        store, "Singer Sue", email, part, 20, 6_000, "2026-09-01T19:00:00Z"
    )


def _rehearsal(store: Store, day: int) -> Record:
    row = store.create(
        "choir_rehearsals",
        {
            "title": "Weekly rehearsal",
            "starts_at": f"2027-01-{day:02d}T19:00:00Z",
            "ends_at": f"2027-01-{day:02d}T21:00:00Z",
            "venue_label": "Hall",
            "conductor_name": "Conductor Cleo",
        },
    )
    return store.transition("choir_rehearsals", int(row["id"]), "held")


def test_audition_attendance_programme_balance_and_ticket_exact() -> None:
    assert choir.audition_passes("soprano", 18, 5_000) is True
    assert choir.audition_passes("soprano", 17, 9_000) is False
    assert choir.audition_passes("bass", 16, 4_999) is False
    assert choir.attendance_basis_points(3, 4) == 7_500
    assert choir.performance_eligible(3, 4) is True
    assert choir.performance_eligible(2, 4) is False
    assert choir.programme_seconds([300, 240], True) == 1_800
    assert choir.programme_seconds([300, 240], False) == 600
    counts = {"soprano": 10, "alto": 8, "tenor": 6, "bass": 6}
    assert choir.balance_basis_points(counts)["soprano"] == 3_333
    assert choir.weakest_part(counts) == "tenor"
    assert choir.ticket_fee_cents(1_000, 2, True) == 1_320
    assert choir.ticket_fee_cents(1_000, 2, False) == 1_100
    quote = choir.quote_choir(1_000, 2, True, 300)
    assert quote["programme_seconds"] == 1_860
    with pytest.raises(ValidationError, match="at least one piece"):
        choir.programme_seconds([], False)


def test_register_refuses_below_audition_bar(store: Store) -> None:
    singer = _singer(store, "sue@example.org")
    assert singer["part"] == "soprano"
    with pytest.raises(ConflictError, match="audition"):
        choir.register_singer(
            store, "Weak Will", "will@example.org", "tenor", 10, 9_000, "2026-09-01T19:00:00Z"
        )


def test_attendance_eligibility_counts_held_only(store: Store) -> None:
    singer = _singer(store, "sue@example.org")
    rehearsals = [_rehearsal(store, day) for day in (5, 12, 19, 26)]
    for rehearsal in rehearsals[:3]:
        choir.mark_attendance(store, int(rehearsal["id"]), int(singer["id"]), True)
    choir.mark_attendance(store, int(rehearsals[3]["id"]), int(singer["id"]), False)
    with pytest.raises(ConflictError, match="already marked"):
        choir.mark_attendance(store, int(rehearsals[0]["id"]), int(singer["id"]), True)
    eligibility = choir.singer_eligibility(store, int(singer["id"]))
    assert eligibility["rehearsals_held"] == 4
    assert eligibility["rehearsals_attended"] == 3
    assert eligibility["attendance_basis_points"] == 7_500
    assert eligibility["eligible"] is True


def test_programme_copies_position_and_balance(store: Store) -> None:
    _singer(store, "sue@example.org", "soprano")
    alto = _singer(store, "amy@example.org", "alto")
    piece = store.create(
        "choir_pieces",
        {
            "title": "Ave Verum",
            "composer": "Mozart",
            "language": "latin",
            "duration_seconds": 300,
            "difficulty": 3,
            "copies": 1,
        },
    )
    second = store.create(
        "choir_pieces",
        {
            "title": "Hallelujah",
            "composer": "Handel",
            "language": "english",
            "duration_seconds": 240,
            "difficulty": 4,
            "copies": 5,
        },
    )
    performance = store.create(
        "choir_performances",
        {
            "title": "Spring concert",
            "starts_at": "2027-01-30T19:30:00Z",
            "venue_label": "Hall",
            "base_ticket_cents": 1_000,
            "interval": 1,
        },
    )
    choir.add_programme_piece(store, int(performance["id"]), int(piece["id"]), 1)
    choir.add_programme_piece(store, int(performance["id"]), int(second["id"]), 2)
    with pytest.raises(ConflictError, match="already in this programme"):
        choir.add_programme_piece(store, int(performance["id"]), int(second["id"]), 3)
    third = store.create(
        "choir_pieces",
        {
            "title": "Zadok the Priest",
            "composer": "Handel",
            "language": "english",
            "duration_seconds": 330,
            "difficulty": 4,
            "copies": 5,
        },
    )
    with pytest.raises(ConflictError, match="position 1 is taken"):
        choir.add_programme_piece(store, int(performance["id"]), int(third["id"]), 1)
    issued = choir.issue_copy(store, int(piece["id"]), int(alto["id"]), "2027-01-10T19:00:00Z")
    assert issued["copies_left"] == 0
    with pytest.raises(ConflictError, match="all 1 copies"):
        choir.issue_copy(store, int(piece["id"]), int(alto["id"]), "2027-01-11T19:00:00Z")
    returned = choir.return_copy(store, int(issued["id"]))
    assert returned["returned"] == 1
    position = choir.performance_position(store, int(performance["id"]))
    assert position["programme_seconds"] == 1_800
    assert position["ticket_cents"] == 1_320
    balance = choir.choir_balance(store)
    assert balance["active_singers"] == 2
    assert balance["weakest_part"] == "tenor"
    summary = choir.choir_summary(store, JAN, FEB)
    assert summary["performances"] == 1
    assert summary["active_singers"] == 2


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "choir quote")
    require_permission(ctx_factory("operator").actor, "choir attendance-mark")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "choir singers")
    require_permission(ctx_factory("manager").actor, "choir summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = choir.choir_catalogue(ctx_factory("viewer"), {})
    assert catalogue["parts"][0] == "soprano"
    singer = choir.choir_singer_add(
        manager,
        {
            "name": "Singer Sue",
            "email": "sue@example.org",
            "part": "alto",
            "range_semitones": "18",
            "sight_reading_bp": "6000",
            "joined_at": "2026-09-01T19:00:00Z",
        },
    )
    assert singer["part"] == "alto"


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "choir",
        [
            manager(
                choir.choir_singer_add,
                {
                    "name": "Singer Sue",
                    "email": "sue@example.org",
                    "part": "soprano",
                    "range_semitones": "20",
                    "sight_reading_bp": "6000",
                    "joined_at": "2026-09-01T19:00:00Z",
                },
                save="singer",
            ),
            manager(
                choir.choir_rehearsal_add,
                {
                    "title": "Weekly rehearsal",
                    "starts_at": "2027-01-05T19:00:00Z",
                    "ends_at": "2027-01-05T21:00:00Z",
                    "venue_label": "Hall",
                    "conductor_name": "Conductor Cleo",
                },
                save="rehearsal",
            ),
            operator(
                choir.choir_rehearsal_held,
                {"id": ref("rehearsal")},
                save="held",
                checks=(("status", "held"),),
            ),
            operator(
                choir.choir_attendance_mark,
                {"rehearsal_id": ref("rehearsal"), "singer_id": ref("singer"), "present": "true"},
                save="marked",
                checks=(("present", 1),),
            ),
            manager(
                choir.choir_eligibility,
                {"singer_id": ref("singer")},
                save="eligibility",
                checks=(("is:eligible", True),),
            ),
            manager(
                choir.choir_piece_add,
                {
                    "title": "Ave Verum",
                    "composer": "Mozart",
                    "language": "latin",
                    "duration_seconds": "300",
                    "difficulty": "3",
                    "copies": "2",
                },
                save="piece",
            ),
            manager(
                choir.choir_performance_add,
                {
                    "title": "Spring concert",
                    "starts_at": "2027-01-30T19:30:00Z",
                    "venue_label": "Hall",
                    "base_ticket_cents": "1000",
                    "interval": "true",
                },
                save="performance",
            ),
            manager(
                choir.choir_programme_add,
                {"performance_id": ref("performance"), "piece_id": ref("piece"), "position": "1"},
                save="added",
                checks=(("title", "Ave Verum"),),
            ),
            operator(
                choir.choir_copy_issue,
                {
                    "piece_id": ref("piece"),
                    "singer_id": ref("singer"),
                    "issued_at": "2027-01-10T19:00:00Z",
                },
                save="issued",
                checks=(("copies_left", 1),),
            ),
            operator(
                choir.choir_copy_return,
                {"issue_id": ref("issued")},
                save="returned",
                checks=(("returned", 1),),
            ),
            manager(choir.choir_singers, {"part": "soprano"}, checks=(("len", 1),)),
            manager(choir.choir_rehearsals, {"status": "held"}, checks=(("len", 1),)),
            manager(choir.choir_pieces, {"language": "latin"}, checks=(("len", 1),)),
            manager(choir.choir_performances, {}, checks=(("len", 1),)),
            manager(choir.choir_balance_cmd, {}, save="balance", checks=(("active_singers", 1),)),
            manager(
                choir.choir_position,
                {"performance_id": ref("performance")},
                save="position",
                checks=(("pieces", 1),),
            ),
            manager(
                choir.choir_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("rehearsals", 1),),
            ),
            viewer(
                choir.choir_quote,
                {"base_cents": "1000", "pieces": "2", "interval": "true", "piece_seconds": "300"},
                save="quote",
                checks=(("ticket_cents", 1320),),
            ),
        ],
    )


def test_balance_and_programme_edges(store: Store) -> None:
    counts = {"soprano": 5, "alto": 5, "tenor": 5, "bass": 5}
    assert choir.balance_basis_points(counts) == {
        "soprano": 2_500,
        "alto": 2_500,
        "tenor": 2_500,
        "bass": 2_500,
    }
    assert choir.weakest_part({"soprano": 9, "alto": 1, "tenor": 1, "bass": 1}) == "alto"
    assert choir.programme_seconds([60], False) == 90
    assert choir.programme_seconds([60, 60, 60], True) == 1_470
    assert choir.ticket_fee_cents(0, 1, False) == 50
    assert choir.audition_passes("alto", 16, 5_000) is True
    assert choir.audition_passes("tenor", 16, 5_000) is False
    assert choir.performance_eligible(0, 0) is False
    with pytest.raises(ValidationError, match="at least one singer"):
        choir.balance_basis_points({})
    singer = _singer(store, "edge@example.org", "bass")
    eligibility = choir.singer_eligibility(store, int(singer["id"]))
    assert eligibility["rehearsals_held"] == 0
    assert eligibility["attendance_basis_points"] == 0
    assert eligibility["eligible"] is False
