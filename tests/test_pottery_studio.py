"""Pottery studio: cones, shrinkage, shelf space, glaze, unloading."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import pottery_studio as pottery
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _kiln(store: Store, shelf_cm2: int = 2_000) -> Record:
    return store.create(
        "pottery_kilns",
        {
            "code": "KILN-1",
            "name": "Big kiln",
            "shelf_cm2": shelf_cm2,
            "max_celsius": 1_300,
            "serviced_at": "2026-08-01T09:00:00Z",
        },
    )


def _piece(store: Store, diameter_cm: int = 20, weight_grams: int = 2_000) -> Record:
    return store.create(
        "pottery_pieces",
        {
            "maker_name": "Maker Mia",
            "maker_email": "mia@example.org",
            "clay": "stoneware",
            "description": "Soup bowl",
            "weight_grams": weight_grams,
            "diameter_cm": diameter_cm,
            "height_mm": 90,
            "made_at": "2027-01-05T10:00:00Z",
        },
    )


def _firing(store: Store, kiln_id: int, kind: str = "bisque", cone: str = "06") -> Record:
    return store.create(
        "pottery_firings",
        {
            "kiln_id": kiln_id,
            "kind": kind,
            "cone": cone,
            "starts_at": "2027-01-10T08:00:00Z",
            "ends_at": "2027-01-11T08:00:00Z",
            "operator_name": "operator-one",
        },
    )


def test_cone_shrinkage_footprint_glaze_and_fee_exact() -> None:
    assert pottery.cone_celsius("6") == 1_222
    assert pottery.cone_celsius("022") == 600
    assert pottery.fired_size_mm("stoneware", 200) == 176
    assert pottery.wet_size_mm("stoneware", 176) == 200
    assert pottery.fired_size_mm("raku", 200) == 192
    assert pottery.piece_footprint_cm2(20) == 425
    assert pottery.glaze_grams_needed(100, 2) == 40
    assert pottery.glaze_grams_needed(33, 1) == 7
    assert pottery.firing_fee_cents(2_000, "6", "glaze") == 844
    assert pottery.firing_fee_cents(1_000, "06", "raku") == 649
    assert pottery.crack_basis_points(1, 8) == 1_250
    assert pottery.grams_from_kg(Decimal("2.5")) == 2_500
    with pytest.raises(ValidationError, match="whole number"):
        pottery.grams_from_kg(Decimal("2.5005"))
    quote = pottery.quote_pottery("stoneware", 200, 2_000, "6", "glaze")
    assert quote["fired_mm"] == 176
    assert quote["fee_cents"] == 844


def test_load_shelf_capacity_and_cone_ceiling(store: Store) -> None:
    kiln = _kiln(store, shelf_cm2=500)
    firing = _firing(store, int(kiln["id"]))
    piece = _piece(store)
    loaded = pottery.load_piece(store, int(firing["id"]), int(piece["id"]))
    assert loaded["footprint_cm2"] == 425
    assert loaded["peak_celsius"] == 998
    second = _piece(store)
    with pytest.raises(ConflictError, match="shelf holds"):
        pottery.load_piece(store, int(firing["id"]), int(second["id"]))
    with pytest.raises(ValidationError, match="peaks past"):
        store.create(
            "pottery_firings",
            {
                "kiln_id": kiln["id"],
                "kind": "glaze",
                "cone": "10",
                "starts_at": "2027-01-20T08:00:00Z",
                "ends_at": "2027-01-21T08:00:00Z",
                "operator_name": "operator-one",
            },
        )


def test_bisque_glaze_fired_lifecycle_and_cracks(store: Store) -> None:
    kiln = _kiln(store)
    bisque = _firing(store, int(kiln["id"]))
    piece = _piece(store)
    cracked = _piece(store)
    pottery.load_piece(store, int(bisque["id"]), int(piece["id"]))
    pottery.load_piece(store, int(bisque["id"]), int(cracked["id"]))
    store.transition("pottery_firings", int(bisque["id"]), "firing")
    store.transition("pottery_firings", int(bisque["id"]), "cooling")
    done = pottery.complete_firing(store, int(bisque["id"]), (int(cracked["id"]),))
    assert done["pieces_unloaded"] == 2
    assert done["crack_basis_points"] == 5_000
    assert store.get("pottery_pieces", int(piece["id"]))["status"] == "bisque_fired"
    assert store.get("pottery_pieces", int(cracked["id"]))["status"] == "cracked"
    glaze = store.create(
        "pottery_glazes",
        {
            "code": "GLZ-1",
            "name": "Tenmoku",
            "colour": "brown",
            "stock_grams": 40,
            "food_safe": 1,
        },
    )
    used = pottery.glaze_piece(store, int(piece["id"]), int(glaze["id"]), 100, 2)
    assert used["grams"] == 40
    assert used["stock_left_grams"] == 0
    assert store.get("pottery_glazes", int(glaze["id"]))["status"] == "depleted"
    assert store.get("pottery_pieces", int(piece["id"]))["status"] == "glazed"
    restocked = pottery.restock_glaze(store, int(glaze["id"]), 100)
    assert restocked["status"] == "available"
    assert restocked["stock_grams"] == 140


def test_position_due_and_summary(store: Store) -> None:
    kiln = _kiln(store)
    firing = _firing(store, int(kiln["id"]))
    piece = _piece(store)
    pottery.load_piece(store, int(firing["id"]), int(piece["id"]))
    position = pottery.firing_position(store, int(firing["id"]))
    assert position["shelf_used_cm2"] == 425
    assert position["shelf_free_cm2"] == 1_575
    assert position["weight_grams"] == 2_000
    due = pottery.kilns_due(store, datetime(2027, 1, 15, tzinfo=UTC), 30)
    assert [row["code"] for row in due] == ["KILN-1"]
    summary = pottery.pottery_summary(store, JAN, FEB)
    assert summary["firings"] == 1
    assert summary["pieces_made"] == 1
    assert summary["kilns_in_service"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "pottery quote")
    require_permission(ctx_factory("operator").actor, "pottery load")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "pottery pieces")
    require_permission(ctx_factory("manager").actor, "pottery summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = pottery.pottery_catalogue(ctx_factory("viewer"), {})
    assert "stoneware" in catalogue["clays"]
    kiln = pottery.pottery_kiln_add(
        manager,
        {
            "code": "KILN-9",
            "name": "Small kiln",
            "shelf_cm2": "1000",
            "max_celsius": "1250",
            "serviced_at": "2027-01-01T09:00:00Z",
        },
    )
    assert kiln["shelf_cm2"] == 1_000


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "pottery studio",
        [
            manager(
                pottery.pottery_kiln_add,
                {
                    "code": "KILN-2",
                    "name": "Studio kiln",
                    "shelf_cm2": "2000",
                    "max_celsius": "1300",
                    "serviced_at": "2026-08-01T09:00:00Z",
                },
                save="kiln",
            ),
            manager(
                pottery.pottery_firing_add,
                {
                    "kiln_id": ref("kiln"),
                    "kind": "bisque",
                    "cone": "06",
                    "starts_at": "2027-01-10T08:00:00Z",
                    "ends_at": "2027-01-11T08:00:00Z",
                    "operator_name": "operator-one",
                },
                save="firing",
            ),
            manager(
                pottery.pottery_piece_add,
                {
                    "maker_name": "Maker Mia",
                    "maker_email": "mia@example.org",
                    "clay": "stoneware",
                    "description": "Soup bowl",
                    "weight_grams": "2000",
                    "diameter_cm": "20",
                    "height_mm": "90",
                    "made_at": "2027-01-05T10:00:00Z",
                },
                save="piece",
            ),
            operator(
                pottery.pottery_load,
                {"firing_id": ref("firing"), "piece_id": ref("piece")},
                save="loaded",
                checks=(("footprint_cm2", 425),),
            ),
            operator(
                pottery.pottery_firing_start,
                {"id": ref("firing")},
                save="started",
                checks=(("status", "firing"),),
            ),
            operator(
                pottery.pottery_firing_cool,
                {"id": ref("firing")},
                save="cooling",
                checks=(("status", "cooling"),),
            ),
            operator(
                pottery.pottery_firing_complete,
                {"firing_id": ref("firing"), "cracked_piece_ids": ""},
                save="done",
                checks=(("pieces_unloaded", 1),),
            ),
            manager(
                pottery.pottery_glaze_add,
                {
                    "code": "GLZ-2",
                    "name": "Tenmoku",
                    "colour": "brown",
                    "stock_grams": "500",
                    "food_safe": "true",
                },
                save="glaze",
            ),
            operator(
                pottery.pottery_glaze_use,
                {
                    "piece_id": ref("piece"),
                    "glaze_id": ref("glaze"),
                    "area_cm2": "100",
                    "coats": "2",
                },
                save="used",
                checks=(("grams", 40),),
            ),
            manager(
                pottery.pottery_glaze_restock,
                {"glaze_id": ref("glaze"), "grams": "100"},
                save="restocked",
                checks=(("stock_grams", 600),),
            ),
            manager(pottery.pottery_kilns, {"status": "in_service"}, checks=(("len", 1),)),
            manager(pottery.pottery_firings, {"kind": "bisque"}, checks=(("len", 1),)),
            manager(pottery.pottery_pieces, {"clay": "stoneware"}, checks=(("len", 1),)),
            manager(pottery.pottery_loads, {"firing_id": ref("firing")}, checks=(("len", 1),)),
            manager(pottery.pottery_glazes, {}, checks=(("len", 1),)),
            manager(
                pottery.pottery_position,
                {"firing_id": ref("firing")},
                save="position",
                checks=(("pieces_loaded", 1),),
            ),
            manager(
                pottery.pottery_kilns_due,
                {"at": "2027-01-15T00:00:00Z", "within_days": "30"},
                save="due",
                checks=(("len", 1),),
            ),
            manager(
                pottery.pottery_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("firings", 1),),
            ),
            viewer(
                pottery.pottery_quote,
                {
                    "clay": "stoneware",
                    "wet_mm": "200",
                    "weight_grams": "2000",
                    "cone": "6",
                    "kind": "glaze",
                },
                save="quote",
                checks=(("fee_cents", 844),),
            ),
        ],
    )


def test_shrinkage_and_fee_edges(store: Store) -> None:
    assert pottery.fired_size_mm("porcelain", 200) == 170
    assert pottery.fired_size_mm("earthenware", 200) == 188
    assert pottery.fired_size_mm("paper_clay", 200) == 184
    assert pottery.wet_size_mm("porcelain", 170) == 200
    assert pottery.piece_footprint_cm2(1) == 26
    assert pottery.piece_footprint_cm2(10) == 125
    assert pottery.glaze_grams_needed(1, 1) == 1
    assert pottery.glaze_grams_needed(50, 3) == 30
    assert pottery.firing_fee_cents(500, "022", "lustre") == 180
    assert pottery.firing_fee_cents(1_500, "04", "bisque") == 609
    assert pottery.cone_celsius("10") == 1_305
    with pytest.raises(ValidationError, match="cone must be"):
        pottery.cone_celsius("7")
    with pytest.raises(ValidationError, match="clay must be"):
        pottery.fired_size_mm("stone", 100)
    kiln = _kiln(store)
    firing = _firing(store, int(kiln["id"]), kind="glaze", cone="6")
    wet = _piece(store)
    with pytest.raises(ConflictError, match="glaze firing takes glazed"):
        pottery.load_piece(store, int(firing["id"]), int(wet["id"]))
    with pytest.raises(ValidationError, match="within_days"):
        pottery.kilns_due(store, JAN, -1)
    position = pottery.firing_position(store, int(firing["id"]))
    assert position["pieces_loaded"] == 0
    assert position["shelf_free_cm2"] == 2_000
