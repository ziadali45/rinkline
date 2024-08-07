"""Officials: grade gates, rest caps, exact computed fees."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import officials
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def official(ctx: Ctx, grade: str = "senior_referee", name: str = "Rae Ref") -> Record:
    return officials.add_official(
        ctx("manager"),
        {
            "name": name,
            "email": f"{name.split()[0].lower()}@example.org",
            "grade": grade,
            "certified_at": "2027-01-01T00:00:00Z",
            "certification_expires_at": "2028-01-01T00:00:00Z",
        },
    )


def assign(
    ctx: Ctx,
    person: Record,
    starts: str = "2027-02-01T18:00:00Z",
    ends: str = "2027-02-01T20:30:00Z",
    role: str = "referee",
    travel_km: str = "20",
    is_final: str = "false",
) -> Record:
    return officials.assign(
        ctx("operator"),
        {
            "official_id": str(person["id"]),
            "fixture": "Home v Away",
            "role": role,
            "starts_at": starts,
            "ends_at": ends,
            "travel_km": travel_km,
            "is_final": is_final,
        },
    )


def test_fee_arithmetic_is_exact() -> None:
    # Referee base 7500, senior uplift 25% = 1875, final premium 3750,
    # travel 20 km x 45 = 900: total 14025.
    assert officials.fee_cents("senior_referee", "referee", 20, True) == 14_025
    assert officials.fee_cents("linesperson", "linesperson", 0, False) == 4_500
    assert officials.fee_cents("referee", "goal_judge", 10, False) == 3_750
    with pytest.raises(ValidationError, match="unknown officiating role"):
        officials.fee_cents("referee", "mascot", 0, False)


def test_grade_gates_roles_and_finals(ctx_factory: Ctx) -> None:
    junior = official(ctx_factory, grade="linesperson", name="Lou Lines")
    with pytest.raises(ConflictError, match="may not work as referee"):
        assign(ctx_factory, junior)
    with pytest.raises(ConflictError, match="only a senior_referee"):
        assign(
            ctx_factory,
            official(ctx_factory, grade="referee", name="Mid Ref"),
            is_final="true",
        )
    entry = assign(ctx_factory, official(ctx_factory), is_final="true")
    assert entry["fee_cents"] == 14_025


def test_certification_must_cover_the_game(ctx_factory: Ctx) -> None:
    person = official(ctx_factory)
    with pytest.raises(ConflictError, match="certification expires"):
        assign(ctx_factory, person, "2027-12-31T22:00:00Z", "2028-01-01T00:30:00Z")
    edge = assign(ctx_factory, person, "2027-12-31T21:00:00Z", "2027-12-31T23:59:00Z")
    assert edge["status"] == "assigned"


def test_overlap_rest_and_daily_cap(ctx_factory: Ctx) -> None:
    person = official(ctx_factory)
    assign(ctx_factory, person)  # 18:00-20:30
    with pytest.raises(ConflictError, match="overlaps assignment"):
        assign(ctx_factory, person, "2027-02-01T20:00:00Z", "2027-02-01T22:00:00Z")
    with pytest.raises(ConflictError, match="90 minutes rest"):
        assign(ctx_factory, person, "2027-02-01T21:30:00Z", "2027-02-01T23:00:00Z")
    assign(ctx_factory, person, "2027-02-01T12:00:00Z", "2027-02-01T14:00:00Z")
    with pytest.raises(ConflictError, match="already working 2 games"):
        assign(ctx_factory, person, "2027-02-01T08:00:00Z", "2027-02-01T10:00:00Z")


def test_complete_pay_exact_fee_and_decline_window(ctx_factory: Ctx) -> None:
    person = official(ctx_factory)
    entry = assign(ctx_factory, person)
    with pytest.raises(ConflictError, match="not ended"):
        officials.complete(
            ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-01T19:00:00Z"}
        )
    officials.complete(
        ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-01T20:45:00Z"}
    )
    with pytest.raises(ValidationError, match="must equal the computed fee"):
        officials.pay(
            ctx_factory("manager"),
            {"id": str(entry["id"]), "amount_cents": "1", "at": "2027-02-02T09:00:00Z"},
        )
    paid = officials.pay(
        ctx_factory("manager"),
        {
            "id": str(entry["id"]),
            "amount_cents": str(entry["fee_cents"]),
            "at": "2027-02-02T09:00:00Z",
        },
    )
    assert paid["status"] == "paid"
    later = assign(ctx_factory, person, "2027-02-05T18:00:00Z", "2027-02-05T20:00:00Z")
    with pytest.raises(ConflictError, match="inside 12 hours"):
        officials.decline(
            ctx_factory("operator"), {"id": str(later["id"]), "at": "2027-02-05T10:00:00Z"}
        )
    declined = officials.decline(
        ctx_factory("operator"), {"id": str(later["id"]), "at": "2027-02-04T10:00:00Z"}
    )
    assert declined["status"] == "declined"


def test_fees_expiring_and_permissions(ctx_factory: Ctx) -> None:
    person = official(ctx_factory)
    entry = assign(ctx_factory, person)
    officials.complete(
        ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-02-01T21:00:00Z"}
    )
    report = officials.fees(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["outstanding_cents"] == entry["fee_cents"]
    assert report["by_official"]["Rae Ref"]["games"] == 1
    soon = officials.expiring(ctx_factory("manager"), {"at": "2027-12-01T00:00:00Z", "days": "45"})
    assert [row["id"] for row in soon] == [person["id"]]
    assert officials.catalogue(ctx_factory("viewer"), {})["max_games_per_day"] == 2
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "officials pay")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "officials assign")
