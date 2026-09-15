"""The shared store: one validation/transition implementation for all."""

from __future__ import annotations

import pytest

from rinkline.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
)
from rinkline.store import Record, Store


def make_sheet(store: Store, name: str = "Main rink") -> Record:
    return store.create(
        "ice_sheets",
        {"name": name, "length_m": 60, "width_m": 30, "current_thickness_mm": 35},
    )


def test_create_applies_defaults_and_timestamps(store: Store) -> None:
    sheet = make_sheet(store)
    assert sheet["status"] == "active"
    assert sheet["last_resurfaced_at"] is None
    assert sheet["created_at"].endswith("Z")
    assert sheet["id"] == 1


def test_missing_and_blank_required_fields(store: Store) -> None:
    with pytest.raises(ValidationError, match="width_m is required"):
        store.create("ice_sheets", {"name": "X", "length_m": 60, "current_thickness_mm": 35})
    with pytest.raises(ValidationError, match="name must not be blank"):
        make_sheet(store, name="   ")


def test_unknown_field_and_table_rejected(store: Store) -> None:
    with pytest.raises(ValidationError, match="no field"):
        store.create(
            "ice_sheets",
            {"name": "X", "length_m": 60, "width_m": 30, "current_thickness_mm": 35, "altitude": 3},
        )
    with pytest.raises(ValidationError, match="unknown table"):
        store.create(" Zambonis".strip().lower(), {})


def test_type_coercion_from_cli_strings(store: Store) -> None:
    sheet = store.create(
        "ice_sheets",
        {"name": "Strings", "length_m": "60.5", "width_m": "30", "current_thickness_mm": "35"},
    )
    assert sheet["length_m"] == 60.5
    with pytest.raises(ValidationError, match="must be a valid float"):
        store.create(
            "ice_sheets",
            {"name": "Bad", "length_m": "wide", "width_m": 30, "current_thickness_mm": 35},
        )


def test_range_and_choice_validation(store: Store) -> None:
    with pytest.raises(ValidationError, match="current_thickness_mm must be >= 20"):
        store.create(
            "ice_sheets",
            {"name": "Thin", "length_m": 60, "width_m": 30, "current_thickness_mm": 12},
        )
    sheet = make_sheet(store)
    with pytest.raises(ValidationError, match="status must be one of"):
        store.update("ice_sheets", int(sheet["id"]), {"status": "melting"})


def test_unique_column_conflict(store: Store) -> None:
    make_sheet(store)
    with pytest.raises(ConflictError, match="already exists"):
        make_sheet(store)


def test_missing_foreign_key_is_typed_without_raw_sqlite_text(store: Store) -> None:
    # wristband_purchases has no validator loading its stock row, so
    # the reference reaches SQLite: the FK failure must surface as
    # a typed validation error, never raw constraint text.
    with pytest.raises(ValidationError) as caught:
        store.add(
            "wristband_purchases",
            stock_id=999_999,
            bought_at="2027-01-01T10:00:00Z",
            bands=10,
            cost_cents=100,
            supplier="Bands Ltd",
        )
    message = str(caught.value)
    assert "referenced record does not exist" in message
    assert "FOREIGN KEY" not in message
    assert "constraint" not in message.lower()
    assert store.count("wristband_purchases") == 0


def test_unique_race_is_typed_without_raw_sqlite_text(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate the check-then-act race: the pre-check passes (as it
    # would for a concurrent writer) and the database unique index
    # is the arbiter on both create and update.
    store.add("wristband_stock", colour="red", kind="paper", reorder_point=10)
    blue = store.add("wristband_stock", colour="blue", kind="vinyl", reorder_point=10)
    monkeypatch.setattr(store, "_check_unique", lambda *args, **kwargs: None)
    with pytest.raises(ConflictError) as created:
        store.add("wristband_stock", colour="red", kind="fabric", reorder_point=10)
    assert "colour='red' already exists" in str(created.value)
    assert "UNIQUE" not in str(created.value)
    with pytest.raises(ConflictError) as updated:
        store.update("wristband_stock", int(blue["id"]), {"kind": "paper"})
    assert "kind='paper' already exists" in str(updated.value)
    assert "UNIQUE" not in str(updated.value)
    assert store.get("wristband_stock", int(blue["id"]))["kind"] == "vinyl"


def test_immutable_field_cannot_change(store: Store, sheet: Record) -> None:
    session = store.create(
        "sessions",
        {
            "sheet_id": sheet["id"],
            "title": "Public",
            "starts_at": "2026-12-26T18:00:00Z",
            "ends_at": "2026-12-26T20:00:00Z",
            "base_price_cents": 1200,
        },
    )
    with pytest.raises(ValidationError, match="sheet_id cannot be changed"):
        store.update("sessions", int(session["id"]), {"sheet_id": 999})


def test_transition_lifecycle_enforced(store: Store) -> None:
    sheet = make_sheet(store)
    closed = store.transition("ice_sheets", int(sheet["id"]), "closed")
    assert closed["status"] == "closed"
    with pytest.raises(TransitionError, match="cannot move from 'closed' to 'resurfacing'"):
        store.transition("ice_sheets", int(sheet["id"]), "resurfacing")
    reopened = store.transition("ice_sheets", int(sheet["id"]), "active")
    assert reopened["status"] == "active"


def test_get_missing_and_list_filters(store: Store) -> None:
    with pytest.raises(NotFoundError, match="does not exist"):
        store.get("ice_sheets", 4242)
    make_sheet(store, "A rink")
    make_sheet(store, "B rink")
    assert [s["name"] for s in store.list("ice_sheets", order="name")] == ["A rink", "B rink"]
    assert store.count("ice_sheets", {"status": "active"}) == 2
    with pytest.raises(ValidationError, match="cannot filter"):
        store.list("ice_sheets", where={"altitude": 1})
