"""Fencing club: bout winners, kit bar, entries, pool standings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import fencing_club as fencing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _fencer(store: Store, email: str, name: str = "Fencer Fay") -> Record:
    return store.create(
        "fencing_fencers",
        {
            "name": name,
            "email": email,
            "weapon": "foil",
            "licence_until": "2027-12-31T00:00:00Z",
        },
    )


def _competition(store: Store, capacity: int = 8) -> Record:
    return store.create(
        "fencing_competitions",
        {
            "title": "Winter foil",
            "weapon": "foil",
            "starts_at": "2027-01-20T09:00:00Z",
            "ends_at": "2027-01-20T17:00:00Z",
            "capacity": capacity,
            "base_fee_cents": 2_000,
        },
    )


def test_bout_winner_cards_indicator_ranking_and_kit_exact() -> None:
    assert fencing.bout_winner("pool", 5, 2) == "left"
    assert fencing.bout_winner("pool", 4, 4) == "draw"
    assert fencing.bout_winner("direct_elimination", 14, 15) == "right"
    with pytest.raises(ValidationError, match="no winner"):
        fencing.bout_winner("direct_elimination", 14, 14)
    with pytest.raises(ValidationError, match="both fencers"):
        fencing.bout_winner("pool", 5, 5)
    assert fencing.card_penalty_hits(1, 2) == 2
    with pytest.raises(ValidationError, match="second yellow"):
        fencing.card_penalty_hits(2, 0)
    assert fencing.indicator(10, 5) == 5
    assert fencing.victory_basis_points(3, 4) == 7_500
    assert fencing.ranking_points(3, 7, 8) == 343
    assert fencing.kit_passes("foil", 500, 90, 12_000) is True
    assert fencing.kit_passes("foil", 501, 90, 12_000) is False
    assert fencing.kit_passes("epee", 770, 90, 11_999) is False
    assert fencing.entry_fee_cents(2_000, 2) == 3_000
    assert fencing.grams_from_kg(Decimal("0.5")) == 500
    quote = fencing.quote_fencing(2_000, 2, 3, 4)
    assert quote["fee_cents"] == 3_000


def _entered(store: Store, competition: Record, email: str, name: str) -> Record:
    fencer = _fencer(store, email, name)
    entry = fencing.enter_competition(store, int(competition["id"]), int(fencer["id"]), 1)
    store.transition("fencing_entries", int(entry["id"]), "checked_in")
    return fencer


def test_entries_bouts_standings_and_position(store: Store) -> None:
    competition = _competition(store)
    piste = store.create("fencing_pistes", {"code": "PISTE-1", "length_m": 14, "conductive": 1})
    ana = _entered(store, competition, "ana@example.org", "Ana")
    bea = _entered(store, competition, "bea@example.org", "Bea")
    cy = _entered(store, competition, "cy@example.org", "Cy")
    with pytest.raises(ConflictError, match="already entered"):
        fencing.enter_competition(store, int(competition["id"]), int(ana["id"]), 1)
    store.transition("fencing_competitions", int(competition["id"]), "running")
    bout = fencing.record_bout(
        store,
        int(competition["id"]),
        int(piste["id"]),
        int(ana["id"]),
        int(bea["id"]),
        "pool",
        5,
        2,
        0,
        0,
        "2027-01-20T10:00:00Z",
    )
    assert bout["winner"] == "left"
    assert bout["winner_id"] == ana["id"]
    fencing.record_bout(
        store,
        int(competition["id"]),
        int(piste["id"]),
        int(ana["id"]),
        int(cy["id"]),
        "pool",
        5,
        3,
        1,
        1,
        "2027-01-20T10:20:00Z",
    )
    fencing.record_bout(
        store,
        int(competition["id"]),
        int(piste["id"]),
        int(bea["id"]),
        int(cy["id"]),
        "pool",
        5,
        4,
        0,
        0,
        "2027-01-20T10:40:00Z",
    )
    standings = fencing.pool_standings(store, int(competition["id"]))
    assert [row["name"] for row in standings] == ["Ana", "Bea", "Cy"]
    assert standings[0]["victories"] == 2
    assert standings[0]["indicator"] == 5
    assert standings[0]["victory_basis_points"] == 10_000
    assert standings[1]["indicator"] == -2
    position = fencing.competition_position(store, int(competition["id"]))
    assert position["entries"] == 3
    assert position["bouts"] == 3
    assert position["hits_scored"] == 24
    assert position["red_cards"] == 1
    assert position["fees_cents"] == 6_000


def test_kit_check_computed_and_licences_due(store: Store) -> None:
    fencer = _fencer(store, "fay@example.org")
    passed = fencing.check_kit(
        store, int(fencer["id"]), "2027-01-10T09:00:00Z", "armourer-one", 480, 90, 13_000
    )
    assert passed["passed"] == 1
    failed = fencing.check_kit(
        store, int(fencer["id"]), "2027-01-11T09:00:00Z", "armourer-one", 480, 90, 9_000
    )
    assert failed["passed"] == 0
    due = fencing.licences_due(store, datetime(2027, 12, 1, tzinfo=UTC), 60)
    assert len(due) == 1
    assert due[0]["days_left"] == 30
    summary = fencing.fencing_summary(store, JAN, FEB)
    assert summary["kit_checks"] == 2
    assert summary["kit_failures"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "fencing quote")
    require_permission(ctx_factory("operator").actor, "fencing bout-record")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "fencing fencers")
    require_permission(ctx_factory("manager").actor, "fencing summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = fencing.fencing_catalogue(ctx_factory("viewer"), {})
    assert catalogue["weapons"][0] == "foil"
    fencer = fencing.fencing_fencer_add(
        manager,
        {
            "name": "Fencer Fay",
            "email": "fay@example.org",
            "weapon": "epee",
            "licence_until": "2027-12-31T00:00:00Z",
        },
    )
    assert fencer["weapon"] == "epee"


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "fencing club",
        [
            manager(
                fencing.fencing_fencer_add,
                {
                    "name": "Ana",
                    "email": "ana@example.org",
                    "weapon": "foil",
                    "licence_until": "2027-12-31T00:00:00Z",
                },
                save="ana",
            ),
            manager(
                fencing.fencing_fencer_add,
                {
                    "name": "Bea",
                    "email": "bea@example.org",
                    "weapon": "foil",
                    "licence_until": "2027-12-31T00:00:00Z",
                },
                save="bea",
            ),
            manager(
                fencing.fencing_piste_add,
                {"code": "PISTE-1", "length_m": "14", "conductive": "true"},
                save="piste",
            ),
            manager(
                fencing.fencing_competition_add,
                {
                    "title": "Winter foil",
                    "weapon": "foil",
                    "starts_at": "2027-01-20T09:00:00Z",
                    "ends_at": "2027-01-20T17:00:00Z",
                    "capacity": "8",
                    "base_fee_cents": "2000",
                },
                save="competition",
            ),
            *(
                step
                for fencer in ("ana", "bea")
                for step in (
                    manager(
                        fencing.fencing_enter,
                        {
                            "competition_id": ref("competition"),
                            "fencer_id": ref(fencer),
                            "weapons_entered": "1",
                        },
                        save=f"entry_{fencer}",
                    ),
                    operator(
                        fencing.fencing_entry_check_in,
                        {"id": ref(f"entry_{fencer}")},
                        checks=(("status", "checked_in"),),
                    ),
                )
            ),
            operator(
                fencing.fencing_competition_start,
                {"id": ref("competition")},
                save="started",
                checks=(("status", "running"),),
            ),
            operator(
                fencing.fencing_bout_record,
                {
                    "competition_id": ref("competition"),
                    "piste_id": ref("piste"),
                    "left_id": ref("ana"),
                    "right_id": ref("bea"),
                    "kind": "pool",
                    "left_hits": "5",
                    "right_hits": "2",
                    "yellow_cards": "0",
                    "red_cards": "0",
                    "fenced_at": "2027-01-20T10:00:00Z",
                },
                save="bout",
                checks=(("winner", "left"),),
            ),
            operator(
                fencing.fencing_kit_check,
                {
                    "fencer_id": ref("ana"),
                    "checked_at": "2027-01-10T09:00:00Z",
                    "checker_name": "armourer-one",
                    "weight_grams": "480",
                    "blade_cm": "90",
                    "mask_punch_grams": "13000",
                },
                save="kit",
                checks=(("passed", 1),),
            ),
            manager(fencing.fencing_fencers, {"weapon": "foil"}, checks=(("len", 2),)),
            manager(fencing.fencing_pistes, {}, checks=(("len", 1),)),
            manager(fencing.fencing_competitions, {"weapon": "foil"}, checks=(("len", 1),)),
            manager(
                fencing.fencing_entries,
                {"competition_id": ref("competition")},
                checks=(("len", 2),),
            ),
            manager(fencing.fencing_bouts, {"kind": "pool"}, checks=(("len", 1),)),
            manager(
                fencing.fencing_standings,
                {"competition_id": ref("competition")},
                save="standings",
                checks=(("0.name", "Ana"),),
            ),
            manager(
                fencing.fencing_licences_due,
                {"at": "2027-12-01T00:00:00Z", "within_days": "60"},
                save="due",
                checks=(("len", 2),),
            ),
            manager(
                fencing.fencing_position,
                {"competition_id": ref("competition")},
                save="position",
                checks=(("bouts", 1),),
            ),
            manager(
                fencing.fencing_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("bouts", 1),),
            ),
            viewer(
                fencing.fencing_quote,
                {"base_cents": "2000", "weapons_entered": "2", "victories": "3", "bouts": "4"},
                save="quote",
                checks=(("fee_cents", 3000),),
            ),
        ],
    )


def test_bout_and_kit_edges(store: Store) -> None:
    assert fencing.bout_winner("pool", 0, 0) == "draw"
    assert fencing.bout_winner("pool", 3, 5) == "right"
    assert fencing.bout_winner("direct_elimination", 15, 14) == "left"
    with pytest.raises(ValidationError, match="must sit 0-5"):
        fencing.bout_winner("pool", 6, 0)
    with pytest.raises(ValidationError, match="kind must be"):
        fencing.bout_winner("team", 5, 0)
    assert fencing.kit_passes("sabre", 500, 88, 12_000) is True
    assert fencing.kit_passes("sabre", 500, 89, 12_000) is False
    assert fencing.entry_fee_cents(2_000, 1) == 2_000
    assert fencing.entry_fee_cents(2_000, 3) == 4_000
    assert fencing.ranking_points(0, -10, 8) == -42
    competition = _competition(store, capacity=2)
    first = _fencer(store, "first@example.org", "First")
    fencing.enter_competition(store, int(competition["id"]), int(first["id"]), 1)
    second = _fencer(store, "second@example.org", "Second")
    fencing.enter_competition(store, int(competition["id"]), int(second["id"]), 1)
    third = _fencer(store, "third@example.org", "Third")
    with pytest.raises(ConflictError, match="full at 2"):
        fencing.enter_competition(store, int(competition["id"]), int(third["id"]), 1)
    standings = fencing.pool_standings(store, int(competition["id"]))
    assert standings == []
