"""Lessons slice: level progression, coach limits, pricing."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import lessons
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def make_coach(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "name": "Iris",
        "certified_level": "5",
        "hourly_rate_cents": "6000",
        "max_students": "12",
    }
    args.update(overrides)
    return lessons.add_coach(ctx("manager"), args)


def make_lesson(ctx: Ctx, coach: Record, sheet: Record, **overrides: str) -> Record:
    args = {
        "coach_id": str(coach["id"]),
        "sheet_id": str(sheet["id"]),
        "title": "Edges and turns",
        "level": "3",
        "starts_at": "2027-01-05T17:00:00Z",
        "ends_at": "2027-01-05T18:00:00Z",
        "capacity": "10",
    }
    args.update(overrides)
    return lessons.add_lesson(ctx("manager"), args)


def test_lesson_price_exact(ctx_factory: Ctx, sheet: Record) -> None:
    # 6000 cents/h, level 3 (+20%), 60 min, split over 10 -> 720 -> 750.
    assert lessons.lesson_price_cents(6000, 3, 60, 10) == 750
    assert lessons.lesson_price_cents(6000, 1, 30, 10) == 300
    lesson = make_lesson(ctx_factory, make_coach(ctx_factory), sheet)
    assert lesson["price_cents"] == 750


def test_promotion_rule_boundaries() -> None:
    assert lessons.promotion_outcome(2, 3, 75) == ("promoted", 3)
    assert lessons.promotion_outcome(2, 3, 74) == ("repeat", 2)
    assert lessons.promotion_outcome(2, 3, 59) == ("remedial", 2)
    assert lessons.promotion_outcome(3, 3, 100) == ("repeat", 3)  # consolidation
    assert lessons.promotion_outcome(7, 8, 90) == ("promoted", 8)
    with pytest.raises(ValidationError, match="0-100"):
        lessons.promotion_outcome(2, 3, 101)


def test_coach_group_size_capped_by_certification(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="safe group size"):
        make_coach(ctx_factory, name="Novice", certified_level="1", max_students="10")
    coach = make_coach(ctx_factory, name="Novice", certified_level="1", max_students="6")
    assert coach["max_students"] == 6


def test_lesson_above_certification_refused(ctx_factory: Ctx, sheet: Record) -> None:
    coach = make_coach(ctx_factory, certified_level="2", max_students="8")
    with pytest.raises(ValidationError, match="exceeds coach certification"):
        make_lesson(ctx_factory, coach, sheet, level="3", capacity="8")


def test_enrolment_level_window_and_duplicates(ctx_factory: Ctx, sheet: Record) -> None:
    lesson = make_lesson(ctx_factory, make_coach(ctx_factory), sheet)
    enrol_args = {"lesson_id": str(lesson["id"]), "student_name": "Sam"}
    with pytest.raises(ValidationError, match="not level 1"):
        lessons.enrol(ctx_factory("operator"), {**enrol_args, "current_level": "1"})
    enrolled = lessons.enrol(ctx_factory("operator"), {**enrol_args, "current_level": "2"})
    assert enrolled["status"] == "enrolled"
    with pytest.raises(ConflictError, match="already enrolled"):
        lessons.enrol(ctx_factory("operator"), {**enrol_args, "current_level": "3"})


def test_lesson_capacity_is_hard(ctx_factory: Ctx, sheet: Record) -> None:
    lesson = make_lesson(ctx_factory, make_coach(ctx_factory), sheet, capacity="1")
    lessons.enrol(
        ctx_factory("operator"),
        {"lesson_id": str(lesson["id"]), "student_name": "Sam", "current_level": "3"},
    )
    with pytest.raises(ConflictError, match="is full"):
        lessons.enrol(
            ctx_factory("operator"),
            {"lesson_id": str(lesson["id"]), "student_name": "Jo", "current_level": "3"},
        )
    shown = lessons.show_lesson(ctx_factory("viewer"), {"id": str(lesson["id"])})
    assert shown["places_left"] == 0


def test_assessment_promotes_and_is_final(ctx_factory: Ctx, sheet: Record) -> None:
    lesson = make_lesson(ctx_factory, make_coach(ctx_factory), sheet)
    enrolment = lessons.enrol(
        ctx_factory("operator"),
        {"lesson_id": str(lesson["id"]), "student_name": "Sam", "current_level": "2"},
    )
    assessed = lessons.assess(
        ctx_factory("operator"), {"id": str(enrolment["id"]), "assessment_score": "80"}
    )
    assert assessed["outcome"] == "promoted"
    assert assessed["promoted_to_level"] == 3
    with pytest.raises(Exception, match="final"):
        lessons.assess(
            ctx_factory("operator"), {"id": str(enrolment["id"]), "assessment_score": "80"}
        )


def test_coach_cannot_teach_twice_at_once(ctx_factory: Ctx, sheet: Record) -> None:
    coach = make_coach(ctx_factory)
    make_lesson(ctx_factory, coach, sheet)
    with pytest.raises(ConflictError, match="already teaches"):
        make_lesson(
            ctx_factory,
            coach,
            sheet,
            starts_at="2027-01-05T17:30:00Z",
            ends_at="2027-01-05T18:30:00Z",
        )
    # Back-to-back is fine.
    make_lesson(
        ctx_factory,
        coach,
        sheet,
        starts_at="2027-01-05T18:00:00Z",
        ends_at="2027-01-05T19:00:00Z",
    )


def test_coach_rates_are_manager_only() -> None:
    assert not Actor(id=1, name="vic", role="viewer").can("coaches list")
    assert Actor(id=2, name="mia", role="manager").can("coaches list")
    assert Actor(id=3, name="ola", role="operator").can("lessons enrol")
