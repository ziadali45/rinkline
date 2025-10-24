"""Progression waitlist module, imported directly.

The readiness computation lives in ``progression_waitlist`` and is
re-exported through ``progression``; these tests pin the module
itself so the split cannot silently lose its only coverage.
"""

from __future__ import annotations

from rinkline import progression_waitlist as waitlist
from rinkline.store import Record


def _milestone(level: int, score: int, skill: str, status: str = "verified") -> Record:
    return {"level": level, "score": score, "skill": skill, "status": status}


def test_readiness_boundary_average_and_count() -> None:
    rows = [
        _milestone(3, 70, "edges"),
        _milestone(3, 75, "crossovers"),
        _milestone(3, 80, "turns"),
        _milestone(3, 100, "spirals", status="recorded"),
        _milestone(2, 100, "glides"),
    ]
    report = waitlist.progress_report("Sam Skater", rows)
    assert report["current_level"] == 3
    assert report["verified_milestones"] == 4
    assert report["recorded_milestones"] == 1
    assert report["average_score_at_level"] == 75.0
    assert report["skills_at_level"] == ["crossovers", "edges", "turns"]
    assert report["ready_for_assessment"] is True
    assert report["next_level"] == 4
    below = waitlist.progress_report("Sam Skater", [*rows[:2], _milestone(3, 79, "turns")])
    assert below["average_score_at_level"] == 74.67
    assert below["ready_for_assessment"] is False
    assert below["next_level"] is None


def test_readiness_empty_and_top_level_never_ready() -> None:
    empty = waitlist.progress_report("New Skater", [])
    assert empty["current_level"] == 1
    assert empty["average_score_at_level"] == 0.0
    assert empty["ready_for_assessment"] is False
    top = waitlist.progress_report(
        "Pro Skater",
        [_milestone(8, 90, skill) for skill in ("axels", "lutzes", "spirals")],
    )
    assert top["current_level"] == 8
    assert top["ready_for_assessment"] is False
    assert top["next_level"] is None
    assert waitlist.OFFER_WINDOW_HOURS == 48
    assert waitlist.READINESS_MILESTONES == 3
