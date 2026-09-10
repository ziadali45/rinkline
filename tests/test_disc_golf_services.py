"""Disc golf services: courses, holes, rounds, scores, discs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface
from rinkline import disc_golf as golf
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T10:00:00Z"
DISTANCES = (60, 90, 120, 150, 100, 80, 200, 110, 130)


def make_course(store: Store, holes: int = 9, code: str = "DG-1") -> tuple[int, list[int]]:
    course = golf.add_course(store, code, "Meadow Course", holes, "concrete")
    course_id = int(course["id"])
    hole_ids = []
    for number, distance in enumerate(DISTANCES[:holes], start=1):
        hole = golf.add_hole(store, course_id, number, distance)
        hole_ids.append(int(hole["id"]))
    return course_id, hole_ids


def test_course_size_and_hole_par(store: Store) -> None:
    with pytest.raises(ValidationError, match="9, 18, or 27"):
        golf.add_course(store, "DG-X", "Odd", 12, "turf")
    course = golf.add_course(store, "DG-9", "Meadow", 9, "turf")
    hole = golf.add_hole(store, int(course["id"]), 1, 150)
    assert hole["par"] == 4
    with pytest.raises(ConflictError, match="already stands"):
        golf.add_hole(store, int(course["id"]), 1, 90)
    with pytest.raises(ValidationError, match="outside a 9-hole"):
        golf.add_hole(store, int(course["id"]), 10, 90)


def test_round_needs_every_hole_standing(store: Store) -> None:
    course = golf.add_course(store, "DG-P", "Partial", 9, "natural")
    golf.add_hole(store, int(course["id"]), 1, 90)
    with pytest.raises(ConflictError, match="stands 1 of 9 holes"):
        golf.start_round(store, int(course["id"]), "Sam", "member", START)


def test_round_fee_and_score_names(store: Store) -> None:
    course_id, hole_ids = make_course(store)
    round_row = golf.start_round(store, course_id, "Sam", "guest", START)
    assert round_row["fee_cents"] == 900
    ace = golf.record_score(store, int(round_row["id"]), hole_ids[0], 1, START)
    assert ace["score_name"] == "ace"
    assert ace["relative"] == -1
    birdie = golf.record_score(store, int(round_row["id"]), hole_ids[1], 2, START)
    assert birdie["score_name"] == "birdie"
    with pytest.raises(ConflictError, match="already scored"):
        golf.record_score(store, int(round_row["id"]), hole_ids[1], 3, START)
    position = golf.round_position(store, int(round_row["id"]))
    assert position["aces"] == 1
    assert position["birdies"] == 2
    assert position["throws_so_far"] == 3


def test_complete_round_totals_rating_points(store: Store) -> None:
    course_id, hole_ids = make_course(store)
    round_row = golf.start_round(store, course_id, "Sam", "member", START)
    round_id = int(round_row["id"])
    with pytest.raises(ConflictError, match="0 of 9 holes scored"):
        golf.complete_round(store, round_id)
    pars = [golf.par_for_distance(distance) for distance in DISTANCES]
    for hole_id, par in zip(hole_ids, pars, strict=True):
        golf.record_score(store, round_id, hole_id, par, START)
    completed = golf.complete_round(store, round_id)
    assert completed["total_throws"] == sum(pars)
    assert completed["relative"] == 0
    assert completed["course_par"] == sum(pars)
    assert completed["rating"] == 1_000
    assert completed["league_points"] == 50
    with pytest.raises(ConflictError, match="is completed"):
        golf.complete_round(store, round_id)


def test_score_on_other_course_refused(store: Store) -> None:
    course_id, _hole_ids = make_course(store)
    _other_id, other_holes = make_course(store, code="DG-2")
    round_row = golf.start_round(store, course_id, "Sam", "member", START)
    with pytest.raises(ValidationError, match="another course"):
        golf.record_score(store, int(round_row["id"]), other_holes[0], 3, START)


def test_abandon_round_refund(store: Store) -> None:
    course_id, _hole_ids = make_course(store)
    round_row = golf.start_round(store, course_id, "Sam", "member", START)
    abandoned = golf.abandon_round(store, int(round_row["id"]), "2027-01-08T10:00:00Z")
    assert abandoned["refund_cents"] == 540
    position = golf.course_position(store, course_id)
    assert position["holes_standing"] == 9
    assert position["fees_cents"] == 0


def test_disc_flight_numbers_and_weight(store: Store) -> None:
    disc = golf.add_disc(store, "DISC-1", "Sam", "distance", 12, 5, -1, 3, 175)
    assert disc["stability"] == "overstable"
    with pytest.raises(ValidationError, match="outside the putter band"):
        golf.add_disc(store, "DISC-2", "Jo", "putter", 12, 3, 0, 1, 170)
    with pytest.raises(ValidationError, match="weight ceiling"):
        golf.add_disc(store, "DISC-3", "Jo", "midrange", 5, 4, 0, 1, 180)
    store.transition("discgolf_discs", int(disc["id"]), "lost")
    assert store.get("discgolf_discs", int(disc["id"]))["status"] == "lost"


def test_summary_window(store: Store) -> None:
    course_id, hole_ids = make_course(store)
    round_row = golf.start_round(store, course_id, "Sam", "member", START)
    golf.record_score(store, int(round_row["id"]), hole_ids[0], 1, START)
    golf.add_disc(store, "DISC-9", "Sam", "putter", 2, 3, 0, 1, 170)
    summary = golf.disc_golf_summary(store, JAN, FEB)
    assert summary["courses_by_tee"]["concrete"] == 1
    assert summary["rounds"] == 1
    assert summary["fees_cents"] == 600
    assert summary["discs_by_kind"]["putter"] == 1
    assert summary["aces"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "discgolf quote")
    require_permission(ctx_factory("operator").actor, "discgolf score")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "discgolf rounds")
    require_permission(ctx_factory("manager").actor, "discgolf summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "disc golf",
        [
            manager(
                golf.course_add,
                {"code": "DG-C", "name": "Cli Meadow", "holes_count": "9", "tee_kind": "turf"},
                save="course",
            ),
            *(
                operator(
                    golf.hole_add,
                    {
                        "course_id": ref("course"),
                        "hole_number": str(number),
                        "distance_m": str(distance),
                    },
                    save=f"hole{number}",
                )
                for number, distance in enumerate(DISTANCES, start=1)
            ),
            operator(
                golf.round_start,
                {
                    "course_id": ref("course"),
                    "player_name": "Sam",
                    "member_kind": "member",
                    "started_at": START,
                },
                save="round_row",
            ),
            *(
                operator(
                    golf.score,
                    {
                        "round_id": ref("round_row"),
                        "hole_id": ref(f"hole{number}"),
                        "throws": str(golf.par_for_distance(distance)),
                        "recorded_at": START,
                    },
                )
                for number, distance in enumerate(DISTANCES, start=1)
            ),
            operator(
                golf.round_complete,
                {"id": ref("round_row")},
                save="completed",
                checks=(("relative", 0),),
            ),
            operator(
                golf.disc_add,
                {
                    "code": "DISC-C",
                    "owner_name": "Sam",
                    "disc_kind": "fairway",
                    "speed": "7",
                    "glide": "5",
                    "turn": "-1",
                    "fade": "2",
                    "weight_grams": "172",
                },
                save="disc",
                checks=(("stability", "stable"),),
            ),
            operator(golf.disc_lost, {"id": ref("disc")}, checks=(("status", "lost"),)),
            operator(golf.disc_found, {"id": ref("disc")}, checks=(("status", "in_bag"),)),
            manager(
                golf.quote,
                {"holes_count": "18", "member_kind": "member", "distance_m": "120"},
                save="quote",
                checks=(("fee_cents", 1000),),
            ),
            manager(
                golf.list_courses,
                {"tee_kind": "turf"},
                save="courses",
                checks=(("list:code", ["DG-C"]),),
            ),
            manager(
                golf.summary,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("rounds", 1),),
            ),
        ],
    )


def test_player_rounds_best_card(store: Store) -> None:
    course_id, hole_ids = make_course(store)
    round_row = golf.start_round(store, course_id, "Sam", "member", START)
    round_id = int(round_row["id"])
    for hole_id, distance in zip(hole_ids, DISTANCES, strict=True):
        golf.record_score(store, round_id, hole_id, golf.par_for_distance(distance), START)
    golf.complete_round(store, round_id)
    golf.start_round(store, course_id, "Sam", "member", "2027-01-11T10:00:00Z")
    player = golf.player_rounds(store, "sam")
    assert player["completed"] == 1
    assert player["fees_cents"] == 1_200
    assert player["best_relative"] == 0
    assert len(player["rounds"]) == 2


def test_resting_course_refuses_round(store: Store) -> None:
    course_id, _hole_ids = make_course(store)
    store.transition("discgolf_courses", course_id, "resting")
    with pytest.raises(ConflictError, match="is resting"):
        golf.start_round(store, course_id, "Sam", "member", START)


def test_voided_score_can_be_rescored(store: Store) -> None:
    course_id, hole_ids = make_course(store)
    round_row = golf.start_round(store, course_id, "Sam", "member", START)
    round_id = int(round_row["id"])
    score = golf.record_score(store, round_id, hole_ids[0], 4, START)
    store.transition("discgolf_scores", int(score["id"]), "void")
    rescored = golf.record_score(store, round_id, hole_ids[0], 2, START)
    assert rescored["score_name"] == "par"
    position = golf.round_position(store, round_id)
    assert position["throws_so_far"] == 2


def test_cli_course_lifecycle_and_player_rounds(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    course_id, _hole_ids = make_course(store, code="DG-L")
    course_key = str(course_id)
    assert golf.course_rest(manager, {"id": course_key})["status"] == "resting"
    assert golf.course_reopen(manager, {"id": course_key})["status"] == "open"
    golf.round_start(
        operator,
        {
            "course_id": course_key,
            "player_name": "Sam",
            "member_kind": "member",
            "started_at": START,
        },
    )
    player = golf.player(manager, {"player_name": "Sam"})
    assert len(player["rounds"]) == 1
    assert player["best_relative"] is None
    assert golf.course_close(manager, {"id": course_key})["status"] == "closed"


def test_disc_retire_is_final(store: Store) -> None:
    disc = golf.add_disc(store, "DISC-R", "Sam", "midrange", 5, 4, 0, 1, 172)
    store.transition("discgolf_discs", int(disc["id"]), "retired")
    summary = golf.disc_golf_summary(store, JAN, FEB)
    assert summary["discs_by_kind"]["midrange"] == 1
    assert summary["discs_lost"] == 0


def test_hole_too_short_refused(store: Store) -> None:
    course = golf.add_course(store, "DG-S", "Short", 9, "turf")
    with pytest.raises(ValidationError, match="twenty metres"):
        golf.add_hole(store, int(course["id"]), 1, 10)
