"""Per-slice tests for archives, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import archives
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _archive_item(store: Store) -> Record:
    return store.create(
        "archive_items",
        {
            "title": "1952 championship programme",
            "item_format": "programme",
            "year": 1952,
            "pages": 40,
            "provenance": "Donated by the captain's family, 1998",
            "donor_name": "Family Hart",
            "storage_box": "BOX-12",
            "insurance_value_cents": 250_000,
        },
    )


def test_archive_scan_prices_and_storage_bands() -> None:
    assert archives.scan_cost_cents("photograph", 10) == 1200
    assert archives.scan_cost_cents("film", 3) == 1500
    assert archives.scan_cost_cents("programme", 40) == 2400
    with pytest.raises(ValidationError, match="unknown archive format"):
        archives.scan_cost_cents("scroll", 1)
    with pytest.raises(ValidationError, match="pages must be at least 1"):
        archives.scan_cost_cents("poster", 0)
    # Band edges themselves are inside: 16.0-20.0 C, 35-55% humidity.
    assert archives.storage_breach(160, 35) == "none"
    assert archives.storage_breach(200, 55) == "none"
    assert archives.storage_breach(159, 45) == "cold"
    assert archives.storage_breach(201, 45) == "warm"
    assert archives.storage_breach(180, 34) == "dry"
    assert archives.storage_breach(210, 60) == "warm+damp"


def test_archive_provenance_scan_batches_and_position(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="provenance must not be blank"):
        store.create(
            "archive_items",
            {
                "title": "Mystery puck",
                "item_format": "other",
                "year": 1970,
                "pages": 1,
                "provenance": "  ",
                "storage_box": "BOX-99",
            },
        )
    item = _archive_item(store)
    iid = int(item["id"])
    with pytest.raises(ValidationError, match="batch claims 41 pages; the item holds 40"):
        store.create(
            "archive_scans",
            {
                "item_id": iid,
                "scanned_at": "2027-01-10T09:00:00Z",
                "pages_scanned": 41,
                "cost_cents": 2460,
                "operator_name": "operator-one",
            },
        )
    with pytest.raises(ValidationError, match="cost_cents must be the format-computed 1500"):
        store.create(
            "archive_scans",
            {
                "item_id": iid,
                "scanned_at": "2027-01-10T09:00:00Z",
                "pages_scanned": 25,
                "cost_cents": 1400,
                "operator_name": "operator-one",
            },
        )
    store.create(
        "archive_scans",
        {
            "item_id": iid,
            "scanned_at": "2027-01-10T09:00:00Z",
            "pages_scanned": 25,
            "cost_cents": 1500,
            "operator_name": "operator-one",
        },
    )
    position = archives.digitisation_position(store, iid)
    assert position["pages_scanned"] == 25
    assert position["complete"] is False
    assert position["scan_cost_cents"] == 1500
    assert position["remaining_cost_cents"] == 900  # 15 pages at 60 cents
    store.create(
        "archive_scans",
        {
            "item_id": iid,
            "scanned_at": "2027-01-11T09:00:00Z",
            "pages_scanned": 15,
            "cost_cents": 900,
            "operator_name": "operator-one",
        },
    )
    done = archives.digitisation_position(store, iid)
    assert done["complete"] is True
    assert done["remaining_cost_cents"] == 0
    reading = store.create(
        "archive_storage_readings",
        {
            "read_at": "2027-01-12T09:00:00Z",
            "store_room": "archive room",
            "temp_tenths_c": 215,
            "humidity_pct": 62,
        },
    )
    assert reading["breach"] == "warm+damp"
    summary = archives.archives_summary(store, JAN, FEB)
    assert summary["pages_scanned"] == 40
    assert summary["scan_cost_cents"] == 2400
    assert summary["storage_breaches"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "archives items")
    require_permission(ctx_factory("viewer").actor, "archives catalogue")


def test_archive_loan_window_insurance_and_late_return(store: Store) -> None:
    item = _archive_item(store)
    iid = int(item["id"])
    with pytest.raises(ValidationError, match="loans run 1-180 days"):
        archives.lend_item(
            store,
            iid,
            "City Museum",
            "Winter Games",
            "2027-01-10T09:00:00Z",
            "2027-07-20T09:00:00Z",
        )
    loan = archives.lend_item(
        store,
        iid,
        "City Museum",
        "Winter Games",
        "2027-01-10T09:00:00Z",
        "2027-04-10T09:00:00Z",
    )
    assert loan["insurance_value_cents"] == 250_000  # carried from the item
    assert store.get("archive_items", iid)["status"] == "on_loan"
    with pytest.raises(ConflictError, match="is on_loan, not stored"):
        archives.lend_item(
            store, iid, "Other Museum", "Retro", "2027-01-11T09:00:00Z", "2027-02-11T09:00:00Z"
        )
    with pytest.raises(ValidationError, match="cannot precede taken_at"):
        archives.return_item(store, int(loan["id"]), "2027-01-09T09:00:00Z")
    returned = archives.return_item(store, int(loan["id"]), "2027-04-15T09:00:00Z")
    assert returned["days_late"] == 5
    assert store.get("archive_items", iid)["status"] == "stored"
