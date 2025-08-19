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
    blades,
    bootdrying,
    bursaries,
    complaints,
    concussion,
    conversion,
    costumes,
    curling,
    dryland,
    mailing,
    netting,
    parties,
    rigging,
    schools,
    sleds,
    snowpit,
    trophies,
    tryouts,
    uniforms,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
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


def test_dryland_schools_complaints_exact(store: Store, sheet: Record) -> None:
    assert dryland.epley_one_rep_max_tenths_kg(1_000, 5) == 1_166
    assert dryland.block_sessions(8, 3) == 24
    assert schools.adults_required(25) == 3
    assert schools.paying_pupils(25) == 23
    assert schools.visit_price_cents(25, 600, True) == 23 * 600 + 25 * 150
    with pytest.raises(ValidationError, match="supervising adults"):
        store.create(
            "school_visits",
            {
                "school_name": "North School",
                "contact_email": "office@north.example",
                "key_stage": "ks2",
                "sheet_id": sheet["id"],
                "starts_at": "2027-02-03T10:00:00Z",
                "ends_at": "2027-02-03T11:00:00Z",
                "pupils": 25,
                "adults": 2,
                "per_pupil_cents": 600,
                "coach_name": "Coach",
            },
        )
    assert complaints.response_deadline("safety", "2027-01-01T09:00:00Z") == (
        "2027-01-03T09:00:00Z"
    )
    assert complaints.compensation_cap("minor") == 5_000


def test_uniforms_blades_snowpit_netting_exact(store: Store) -> None:
    assert uniforms.deposit_cents("jacket") == 4_500
    assert uniforms.refund_cents("jacket", "worn") == 2_250
    assert uniforms.refund_cents("jacket", "damaged") == 0
    assert blades.remaining_depth_tenths_mm([20, 20, 20]) == 1_210
    assert blades.cost_per_hour_cents(90_000, 300) == 300
    assert snowpit.melt_ratio_bps(3_000, 1_000) == 3_333
    assert snowpit.expected_energy_wh(1_000) == 93_000
    assert netting.section_area_tenths_m2(60_000, 3_000) == 1_800
    assert netting.inspection_passes(40, 5, False) is True
    assert netting.inspection_passes(41, 0, False) is False
    with pytest.raises(ValidationError, match="measurement error"):
        store.create(
            "snowpit_loads",
            {
                "dumped_at": "2027-01-05T08:00:00Z",
                "machine": "resurfacer_1",
                "snow_litres": 1_000,
                "meltwater_litres": 900,
                "energy_wh": 90_000,
                "dumped_by": "Jo",
            },
        )


def test_trophies_mailing_rigging_exact(store: Store) -> None:
    # Spaces are unpriced: 11 priced characters in "J. Smith 2027".
    assert trophies.engraving_cents("J. Smith 2027") == 11 * 45
    assert mailing.bounce_rate_bps(2_000, 40) == 200
    assert rigging.working_limit_tenths_kg(500) == 2_500
    assert rigging.utilisation_bps(500, 2_500) == 10_000
    mailing_list = store.create(
        "mailing_lists",
        {"name": "Members", "purpose": "fixture news", "send_cap_per_day": 1_000},
    )
    subscriber = store.create(
        "mailing_subscribers",
        {
            "list_id": mailing_list["id"],
            "address": "fan@example.com",
            "consent_basis": "explicit_signup",
            "consent_at": "2027-01-01T09:00:00Z",
        },
    )
    mailing.unsubscribe(store, int(subscriber["id"]), "2027-02-01T09:00:00Z")
    with pytest.raises(ConflictError, match="fresh consent"):
        store.create(
            "mailing_subscribers",
            {
                "list_id": mailing_list["id"],
                "address": "fan@example.com",
                "consent_basis": "explicit_signup",
                "consent_at": "2027-01-15T09:00:00Z",
            },
        )


def test_conversion_bootdrying_sleds_costumes_exact(store: Store, sheet: Record) -> None:
    assert conversion.panels_needed(1_800.0) == 900
    assert conversion.crew_hours_tenths(900) == 150
    assert bootdrying.cycle_energy_wh(20, 60) == 1_200
    assert sleds.bucket_fits(340, 365) is True
    assert sleds.bucket_fits(340, 390) is False
    assert costumes.alteration_cents(4) == 800 + 480
    assert costumes.deposit_cents(50_000) == 20_000
    plan = store.create(
        "floor_conversions",
        {
            "sheet_id": sheet["id"],
            "event_kind": "concert",
            "starts_at": "2027-05-01T08:00:00Z",
            "ends_at": "2027-05-03T08:00:00Z",
            "crew_size": 6,
            "cost_cents": 120_000,
        },
    )
    assert plan["panels"] == 900


def test_depth_sensitive_commands_need_manager(ctx_factory: Ctx) -> None:
    sensitive = (
        "concussion assessments",
        "billets families",
        "bursaries applications",
        "tryouts ranking",
        "complaints list",
        "mailing subscribers",
        "parties host-swaps",
        "parties feedback-followups",
        "sleds fittings",
        "costumes hires",
    )
    for command in sensitive:
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("curling catalogue", "trophies honours", "schools quote"):
        require_permission(ctx_factory("viewer").actor, command)
