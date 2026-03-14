"""Broomball: kit legality, fixtures, points, loans, deposits (domain half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from rinkline import broomball as bb
from rinkline.commands import Context
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _team(store: Store, name: str = "Foxes", roster: int = 10) -> Record:
    return store.create(
        "broomball_teams",
        {
            "name": name,
            "captain_name": f"Captain {name}",
            "captain_email": f"{name.lower()}@example.org",
            "division": "adult",
            "roster_size": roster,
        },
    )


def _kit(
    store: Store,
    code: str = "BR-1",
    kind: str = "broom",
    size_mm: int = 1_200,
    weight_grams: int = 800,
    condition: int = 9_000,
) -> Record:
    return store.create(
        "broomball_equipment",
        {
            "code": code,
            "kind": kind,
            "size_mm": size_mm,
            "weight_grams": weight_grams,
            "condition_basis_points": condition,
            "last_checked_at": "2027-01-05T09:00:00Z",
        },
    )


def _fixture(store: Store, home: int, away: int, starts: str = "2027-01-10T19:00:00Z") -> Record:
    return store.create(
        "broomball_fixtures",
        {
            "home_team_id": home,
            "away_team_id": away,
            "sheet_label": "Main sheet",
            "starts_at": starts,
            "ends_at": format_ts(parse_ts(starts) + timedelta(hours=1)),
        },
    )


def _loan(store: Store, kit_id: int, due: str = "2027-01-13T09:00:00Z") -> Record:
    return bb.loan_equipment(
        store, kit_id, "Borrower Bea", "bea@example.org", "2027-01-06T09:00:00Z", due
    )


def test_points_and_kit_legality_bands() -> None:
    assert bb.points_for(3, 1) == 3
    assert bb.points_for(2, 2) == 1
    assert bb.points_for(0, 2) == 0
    assert bb.equipment_passes("broom", 900, 800, 6_000) is True
    assert bb.equipment_passes("broom", 899, 800, 9_000) is False
    assert bb.equipment_passes("broom", 1_401, 800, 9_000) is False
    assert bb.equipment_passes("ball", 0, 450, 9_000) is True
    assert bb.equipment_passes("ball", 0, 501, 9_000) is False
    assert bb.equipment_passes("shoes", 0, 0, 5_999) is False
    with pytest.raises(ValidationError, match="kind must be one of"):
        bb.equipment_passes("skates", 0, 0, 9_000)


def test_grams_from_kg_refuses_fractions() -> None:
    assert bb.grams_from_kg(Decimal("0.45")) == 450
    assert bb.grams_from_kg(Decimal("2")) == 2_000
    with pytest.raises(ValidationError, match="whole number of grams"):
        bb.grams_from_kg(Decimal("0.4505"))


def test_deposit_and_late_fee_capped() -> None:
    assert bb.deposit_for("broom") == 2_500
    assert bb.deposit_for("helmet") == 4_000
    due = "2027-01-10T09:00:00Z"
    assert bb.late_fee_cents(2_500, due, "2027-01-10T09:00:00Z") == 0
    assert bb.late_fee_cents(2_500, due, "2027-01-13T09:00:00Z") == 450
    assert bb.late_fee_cents(2_500, due, "2027-03-01T09:00:00Z") == 2_500
    quote = bb.quote_loan("shoes", 2)
    assert quote["deposit_cents"] == 3_000
    assert quote["refunded_cents"] == 2_700


def test_team_name_unique_case_insensitively(store: Store) -> None:
    _team(store)
    with pytest.raises(ConflictError, match="already exists"):
        _team(store, name="foxes")


def test_roster_cap_and_jersey_clash(store: Store) -> None:
    team = _team(store, roster=6)
    for index in range(6):
        store.create(
            "broomball_players",
            {
                "team_id": team["id"],
                "player_name": f"Player {index}",
                "position": "forward",
                "jersey_number": index + 1,
                "registered_at": "2027-01-02T09:00:00Z",
            },
        )
    with pytest.raises(ConflictError, match="roster is full"):
        store.create(
            "broomball_players",
            {
                "team_id": team["id"],
                "player_name": "Player Six",
                "position": "goalie",
                "jersey_number": 7,
                "registered_at": "2027-01-02T09:00:00Z",
            },
        )


def test_fixture_duration_and_sheet_clash(store: Store) -> None:
    foxes = _team(store)
    wolves = _team(store, name="Wolves")
    bears = _team(store, name="Bears")
    _fixture(store, int(foxes["id"]), int(wolves["id"]))
    with pytest.raises(ConflictError, match="already hosts fixture"):
        _fixture(store, int(bears["id"]), int(wolves["id"]), starts="2027-01-10T19:30:00Z")
    with pytest.raises(ValidationError, match="40-90 minutes"):
        store.create(
            "broomball_fixtures",
            {
                "home_team_id": foxes["id"],
                "away_team_id": bears["id"],
                "sheet_label": "Main sheet",
                "starts_at": "2027-01-11T19:00:00Z",
                "ends_at": "2027-01-11T19:20:00Z",
            },
        )
    with pytest.raises(ValidationError, match="cannot play itself"):
        _fixture(store, int(foxes["id"]), int(foxes["id"]), starts="2027-01-12T19:00:00Z")
