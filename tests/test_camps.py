"""Camps: age bands, sibling pricing, waitlist promotion, refunds."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import camps
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_camp(ctx: Ctx, sheet: Record, **overrides: str) -> Record:
    args = {
        "sheet_id": str(sheet["id"]),
        "title": "Half-term hockey camp",
        "starts_at": "2027-02-15T09:00:00Z",
        "ends_at": "2027-02-19T16:00:00Z",
        "capacity": "4",
        "price_cents": "30000",
        "min_age": "7",
        "max_age": "12",
    }
    args.update(overrides)
    return camps.add_camp(ctx("manager"), args)


def enrol(ctx: Ctx, camp: Record, name: str, email: str, birth: str) -> Record:
    return camps.enrol(
        ctx("operator"),
        {
            "camp_id": str(camp["id"]),
            "skater_name": name,
            "guardian_email": email,
            "birth_date": birth,
            "enrolled_at": "2027-01-20T10:00:00Z",
        },
    )


def test_age_and_sibling_price_arithmetic() -> None:
    from rinkline.dates import parse_ts

    start = parse_ts("2027-02-15T09:00:00Z")
    assert camps.age_years("2018-02-15T00:00:00Z", start) == 9
    assert camps.age_years("2018-02-16T00:00:00Z", start) == 8
    assert camps.sibling_price_cents(30_000, 1) == 30_000
    assert camps.sibling_price_cents(30_000, 2) == 27_000
    assert camps.sibling_price_cents(30_000, 3) == 24_000
    assert camps.sibling_price_cents(30_000, 5) == 24_000


def test_age_band_enforced_at_camp_start(ctx_factory: Ctx, sheet: Record) -> None:
    camp = add_camp(ctx_factory, sheet)
    entry = enrol(ctx_factory, camp, "Sam", "guardian@example.com", "2018-06-01T00:00:00Z")
    assert entry["age_at_start"] == 8
    assert entry["price_cents"] == 30_000
    with pytest.raises(ValidationError, match="band is 7-12"):
        enrol(ctx_factory, camp, "Tiny", "other@example.com", "2021-06-01T00:00:00Z")
    with pytest.raises(ValidationError, match="band is 7-12"):
        enrol(ctx_factory, camp, "Old", "other@example.com", "2013-06-01T00:00:00Z")


def test_siblings_discount_by_ordinal(ctx_factory: Ctx, sheet: Record) -> None:
    camp = add_camp(ctx_factory, sheet)
    first = enrol(ctx_factory, camp, "Sam", "family@example.com", "2018-06-01T00:00:00Z")
    second = enrol(ctx_factory, camp, "Jo", "family@example.com", "2017-06-01T00:00:00Z")
    third = enrol(ctx_factory, camp, "Kit", "Family@Example.com", "2016-06-01T00:00:00Z")
    assert (first["sibling_ordinal"], first["price_cents"]) == (1, 30_000)
    assert (second["sibling_ordinal"], second["price_cents"]) == (2, 27_000)
    assert (third["sibling_ordinal"], third["price_cents"]) == (3, 24_000)


def test_waitlist_promotion_and_refund_tiers(ctx_factory: Ctx, sheet: Record) -> None:
    camp = add_camp(ctx_factory, sheet, capacity="4")
    entries = [
        enrol(ctx_factory, camp, f"Skater {n}", f"g{n}@example.com", "2018-06-01T00:00:00Z")
        for n in range(4)
    ]
    waiting = enrol(ctx_factory, camp, "Waiting", "w@example.com", "2018-06-01T00:00:00Z")
    assert waiting["status"] == "waitlisted"
    shown = camps.show_camp(ctx_factory("viewer"), {"id": str(camp["id"])})
    assert shown["places_left"] == 0
    assert shown["waitlisted"] == 1
    camps.pay(
        ctx_factory("operator"),
        {"id": str(entries[0]["id"]), "amount_cents": "30000", "at": "2027-01-21T10:00:00Z"},
    )
    cancelled = camps.cancel(
        ctx_factory("operator"),
        {"id": str(entries[0]["id"]), "cancelled_at": "2027-01-25T10:00:00Z"},
    )
    assert cancelled["refund_cents"] == 30_000  # 21 days notice
    assert cancelled["promoted_enrolment_id"] == waiting["id"]
    promoted = camps.list_enrolments(
        ctx_factory("manager"), {"camp_id": str(camp["id"]), "status": "enrolled"}
    )
    assert waiting["id"] in [row["id"] for row in promoted]


def test_payment_cap_complete_and_summary(ctx_factory: Ctx, sheet: Record) -> None:
    camp = add_camp(ctx_factory, sheet)
    entry = enrol(ctx_factory, camp, "Sam", "g@example.com", "2018-06-01T00:00:00Z")
    with pytest.raises(ValidationError, match="over the 30000 price"):
        camps.pay(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "amount_cents": "30001", "at": "2027-01-21T10:00:00Z"},
        )
    camps.pay(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "amount_cents": "30000", "at": "2027-01-21T10:00:00Z"},
    )
    done = camps.complete_camp(
        ctx_factory("operator"), {"id": str(camp["id"]), "at": "2027-02-19T17:00:00Z"}
    )
    assert done["completed_enrolments"] == 1
    summary = camps.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert summary["booked_cents"] == 30_000
    assert summary["collected_cents"] == 30_000
    assert summary["occupancy_rate"] == 0.25
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "camps enrolments")
