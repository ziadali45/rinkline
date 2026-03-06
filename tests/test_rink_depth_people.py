"""Rink depth people and kit slices: dryland, schools, blades, rigging."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import (
    blades,
    complaints,
    dryland,
    mailing,
    netting,
    rigging,
    schools,
    snowpit,
    trophies,
    uniforms,
)
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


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
