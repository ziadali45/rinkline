"""Rink depth slices: exact arithmetic, refusals, and permissions.

Covers the party host/feedback split and the programme, people,
and site slices added with migrations 134-154. Money is cents,
weights grams, dimensions millimetres, rates basis points —
asserted exactly, including the failure cases.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import (
    billets,
    bursaries,
    concussion,
    curling,
    parties,
    tryouts,
)
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def test_party_host_swap_and_feedback_followup(store: Store, sheet: Record) -> None:
    booking = store.create(
        "party_bookings",
        {
            "host_name": "Sam",
            "contact_email": "sam@example.com",
            "sheet_id": sheet["id"],
            "starts_at": "2027-03-01T14:00:00Z",
            "ends_at": "2027-03-01T16:00:00Z",
            "guests": 25,
            "package": "premium",
        },
    )
    host = parties.roster_host(
        store,
        int(booking["id"]),
        "Alex",
        "lead",
        "2027-03-01T13:30:00Z",
        "2027-03-01T16:30:00Z",
    )
    swap = parties.swap_host(
        store,
        int(host["id"]),
        "Blair",
        "ill",
        "2027-02-28T09:00:00Z",
        "manager-one",
    )
    assert swap["original_name"] == "Alex"
    assert store.get("party_hosts", int(host["id"]))["host_name"] == "Blair"
    with pytest.raises(ConflictError, match="before the party starts"):
        parties.swap_host(
            store,
            int(host["id"]),
            "Casey",
            "late",
            "2027-03-01T14:30:00Z",
            "manager-one",
        )
    feedback = parties.record_feedback(
        store, int(booking["id"]), "2027-03-01T17:00:00Z", 1, "cold room"
    )
    assert feedback["status"] == "flagged"
    with pytest.raises(ConflictError, match="follow-up call"):
        parties.review_feedback(store, int(feedback["id"]), "manager-one", "2027-03-02T09:00:00Z")
    parties.record_followup(
        store,
        int(feedback["id"]),
        "2027-03-02T10:00:00Z",
        "manager-one",
        "refund_offered",
        "apologised",
        5_000,
    )
    position = parties.followup_position(store, int(feedback["id"]))
    assert position["reviewable"] is True
    assert position["refund_offered_cents"] == 5_000
    reviewed = parties.review_feedback(
        store, int(feedback["id"]), "manager-one", "2027-03-02T11:00:00Z"
    )
    assert reviewed["status"] == "reviewed"


def test_curling_and_concussion_arithmetic(store: Store, sheet: Record) -> None:
    assert curling.pebble_water_ml(1_800) == 72_000
    assert curling.match_ready([18_500] * 16) is True
    assert curling.match_ready([18_500] * 15 + [19_900]) is False
    run = curling.prepare_sheet(store, int(sheet["id"]), "2027-01-05T08:00:00Z", "Jo", "match", 450)
    assert run["water_ml"] == 72_000
    with pytest.raises(ValidationError, match="40\\.0"):
        curling.prepare_sheet(store, int(sheet["id"]), "2027-01-06T08:00:00Z", "Jo", "match", 300)
    assert concussion.minimum_return_days(17) == 14
    assert concussion.minimum_return_days(18) == 6
    assert concussion.earliest_return("2027-01-01T10:00:00Z", 16) == ("2027-01-15T10:00:00Z")
    assessment = store.create(
        "concussion_assessments",
        {
            "player_name": "Kit",
            "age_years": 20,
            "incident_at": "2027-01-01T10:00:00Z",
            "assessed_at": "2027-01-01T11:00:00Z",
            "assessor_name": "Medic",
            "symptom_score": 40,
        },
    )
    with pytest.raises(ConflictError, match="next stage is 'rest'"):
        concussion.record_stage(
            store,
            int(assessment["id"]),
            "match_play",
            "2027-01-08T10:00:00Z",
            "Medic",
            True,
        )


def test_billets_bursaries_tryouts_exact(store: Store, sheet: Record) -> None:
    assert billets.stipend_cents(31, 1_800) == 55_800
    assert bursaries.award_cents(10_000, 2_500_000) == 10_000
    assert bursaries.award_cents(10_000, 3_900_000) == 5_000
    assert bursaries.award_cents(10_000, 4_500_001) == 0
    assert bursaries.instalment_plan(10_001, 3) == [3_335, 3_333, 3_333]
    assert tryouts.composite_bps(8, 7, 9) == 7_900
    session = store.create(
        "tryout_sessions",
        {
            "age_group": "u15",
            "season": "2027-28",
            "starts_at": "2027-04-01T09:00:00Z",
            "ends_at": "2027-04-01T12:00:00Z",
            "sheet_id": sheet["id"],
        },
    )
    for evaluator in ("Coach A", "Coach B"):
        store.create(
            "tryout_evaluations",
            {
                "session_id": session["id"],
                "skater_name": "Rin",
                "evaluator_name": evaluator,
                "relationship": "coach",
                "skating": 8,
                "skills": 7,
                "game_sense": 9,
                "evaluated_at": "2027-04-01T10:00:00Z",
            },
        )
    ranked = tryouts.rankings(store, int(session["id"]))
    assert ranked[0]["composite_bps"] == 7_900
    assert ranked[0]["eligible"] is True
    with pytest.raises(ConflictError, match="parent cannot evaluate"):
        store.create(
            "tryout_evaluations",
            {
                "session_id": session["id"],
                "skater_name": "Rin",
                "evaluator_name": "Parent",
                "relationship": "parent",
                "skating": 10,
                "skills": 10,
                "game_sense": 10,
                "evaluated_at": "2027-04-01T10:30:00Z",
            },
        )
