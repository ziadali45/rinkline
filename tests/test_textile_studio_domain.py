"""Textile studio: warp maths, yarn stock, dye ratios, loom bookings (domain half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import textile_studio as textile
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _loom(store: Store, code: str = "LOOM-1", width_cm: int = 80) -> Record:
    return store.create(
        "textile_looms",
        {
            "code": code,
            "name": f"Loom {code}",
            "kind": "floor",
            "width_cm": width_cm,
            "shafts": 8,
        },
    )


def _yarn(store: Store, grams: int = 1_000) -> Record:
    return store.create(
        "textile_yarn_lots",
        {
            "code": "YARN-1",
            "fibre": "wool",
            "colour": "madder red",
            "grams_total": grams,
            "grams_left": grams,
            "price_cents_per_100g": 800,
        },
    )


def _member(store: Store, tier: str = "member", email: str = "mia@example.org") -> Record:
    return store.create(
        "textile_members",
        {
            "name": "Member Mia",
            "email": email,
            "tier": tier,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def _project(store: Store, member_id: int, loom_id: int) -> Record:
    return store.create(
        "textile_projects",
        {
            "member_id": member_id,
            "loom_id": loom_id,
            "title": "Winter Scarf",
            "width_cm": 40,
            "warp_cm": 200,
            "sett_per_cm": 6,
        },
    )


def test_weaving_maths_fees_and_dye_ratios_exact() -> None:
    assert textile.warp_ends(40, 6) == 240
    assert textile.yarn_needed_grams(200, 40, 6, 2) == 2_112
    assert textile.dye_ratio_bp(20, 1_000) == 200
    assert textile.dye_within_range(20, 1_000) is True
    assert textile.dye_within_range(5, 1_000) is False
    assert textile.dye_within_range(100, 1_000) is False
    assert textile.shrinkage_bp(100, 90) == 1_000
    assert textile.shrinkage_bp(80, 80) == 0
    assert textile.booking_fee_cents(120, "member") == 1_200
    assert textile.booking_fee_cents(120, "student") == 600
    assert textile.booking_fee_cents(90, "resident") == 300
    assert textile.booking_minutes("2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z") == 120
    assert textile.yarn_cost_cents(250, 800) == 2_000
    assert textile.tension_passes(7_000) is True
    assert textile.tension_passes(6_999) is False
    assert textile.grams_from_kg(Decimal("1.5")) == 1_500
    quote = textile.quote_textile(40, 200, 6, 2, 120)
    assert quote["warp_ends"] == 240
    assert quote["yarn_needed_grams"] == 2_112
    assert quote["booking_fee_cents"] == 1_200
    with pytest.raises(ValidationError, match="width_cm"):
        textile.warp_ends(0, 6)
    with pytest.raises(ValidationError, match="tier must be"):
        textile.booking_fee_cents(60, "guest")
    with pytest.raises(ValidationError, match="tension_bp"):
        textile.tension_passes(10_001)


def test_project_width_against_loom(store: Store) -> None:
    loom = _loom(store, width_cm=60)
    member = _member(store)
    project = _project(store, int(member["id"]), int(loom["id"]))
    assert project["status"] == "warped"
    with pytest.raises(ValidationError, match="exceeds the loom"):
        store.create(
            "textile_projects",
            {
                "member_id": member["id"],
                "loom_id": loom["id"],
                "title": "Too Wide Blanket",
                "width_cm": 70,
                "warp_cm": 300,
                "sett_per_cm": 4,
            },
        )
    weaving = textile.advance_project(store, int(project["id"]), "weaving")
    assert weaving["status"] == "weaving"
    position = textile.project_position(store, int(project["id"]))
    assert position["warp_ends"] == 240
    assert position["yarn_used_grams"] == 0


def test_loom_booking_fee_clashes_and_checkin(store: Store) -> None:
    loom = _loom(store)
    member = _member(store)
    other = _member(store, tier="student", email="stu@example.org")
    booking = textile.book_loom(
        store,
        int(loom["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
    )
    assert booking["fee_cents"] == 1_200
    assert booking["minutes"] == 120
    with pytest.raises(ConflictError, match="loom already booked"):
        textile.book_loom(
            store,
            int(loom["id"]),
            int(other["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    second_loom = _loom(store, code="LOOM-2")
    with pytest.raises(ConflictError, match="member already weaves"):
        textile.book_loom(
            store,
            int(second_loom["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    checked = textile.check_in_booking(store, int(booking["id"]))
    assert checked["status"] == "checked_in"
    assert store.get("textile_looms", int(loom["id"]))["status"] == "in_use"
    completed = textile.complete_booking(store, int(booking["id"]))
    assert completed["status"] == "completed"
    assert store.get("textile_looms", int(loom["id"]))["status"] == "available"
    student_booking = textile.book_loom(
        store,
        int(loom["id"]),
        int(other["id"]),
        "2027-01-11T10:00:00Z",
        "2027-01-11T12:00:00Z",
    )
    assert student_booking["fee_cents"] == 600
    cancelled = textile.cancel_booking(store, int(student_booking["id"]))
    assert cancelled["status"] == "cancelled"


def test_yarn_use_dye_and_stock_flags(store: Store) -> None:
    loom = _loom(store)
    member = _member(store)
    project = _project(store, int(member["id"]), int(loom["id"]))
    yarn = _yarn(store, grams=1_000)
    used = textile.use_yarn(store, int(yarn["id"]), int(project["id"]), "2027-01-12T09:00:00Z", 250)
    assert used["cost_cents"] == 2_000
    assert used["grams_left"] == 750
    assert used["lot_status"] == "available"
    with pytest.raises(ConflictError, match="holds 750"):
        textile.use_yarn(store, int(yarn["id"]), int(project["id"]), "2027-01-13T09:00:00Z", 800)
    dyed = textile.dye_batch(
        store, int(yarn["id"]), "2027-01-14T09:00:00Z", "Dyer Dee", 500, 20, "deep madder"
    )
    assert dyed["dye_bp"] == 400
    assert dyed["grams_left"] == 250
    with pytest.raises(ValidationError, match="outside the studio range"):
        textile.dye_batch(
            store, int(yarn["id"]), "2027-01-15T09:00:00Z", "Dyer Dee", 200, 1, "pale"
        )
    drained = textile.use_yarn(
        store, int(yarn["id"]), int(project["id"]), "2027-01-16T09:00:00Z", 200
    )
    assert drained["grams_left"] == 50
    assert drained["lot_status"] == "low"
    restocked = textile.restock_yarn(store, int(yarn["id"]), 500)
    assert restocked["grams_left"] == 550
    assert restocked["status"] == "available"
    position = textile.project_position(store, int(project["id"]))
    assert position["yarn_used_grams"] == 450
    assert position["yarn_cost_cents"] == 3_600
