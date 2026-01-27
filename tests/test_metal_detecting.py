"""Metal detecting: consent gate, sweep coverage, find shares."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import metal_detecting as detecting
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
EXPIRY = "2027-06-30T23:59:59Z"


def test_coverage_arithmetic_with_overlap() -> None:
    # 30 cm coil at 24 m/min for an hour sweeps 432 m2 gross;
    # the 20 percent overlap allowance leaves 345 m2 claimed.
    assert detecting.coverage_m2(30, 60) == 345
    assert detecting.coverage_m2(15, 60) == 172
    assert detecting.coverage_bp(345, 3_450) == 1_000
    assert detecting.coverage_bp(0, 3_450) == 0
    with pytest.raises(ValidationError, match="coil_cm must be"):
        detecting.coverage_m2(60, 60)
    with pytest.raises(ValidationError, match="minutes must be"):
        detecting.coverage_m2(30, 0)


def test_landowner_share_splits_by_kind() -> None:
    assert detecting.landowner_share_cents("hoard", 10_001) == 5_001
    assert detecting.landowner_share_cents("artefact", 10_000) == 5_000
    assert detecting.landowner_share_cents("coin", 10_001) == 2_500
    assert detecting.landowner_share_cents("scrap", 0) == 0
    with pytest.raises(ValidationError, match="kind must be one of"):
        detecting.landowner_share_cents("ring", 100)
    quote = detecting.quote_detecting(30, 60, 3_450, "hoard", 10_001)
    assert quote["coverage_m2"] == 345
    assert quote["coverage_bp"] == 1_000
    assert quote["treasure"] is True


def test_consent_gate_refuses_expired_and_withdrawn(store: Store) -> None:
    field = detecting.add_field(store, "FD-1", "Ashford", 5_000, "Pat Moss", EXPIRY)
    fid = int(field["id"])
    assert detecting.consent_live(EXPIRY, EXPIRY)
    assert not detecting.consent_live(EXPIRY, "2027-07-01T00:00:00Z")
    with pytest.raises(ConflictError, match="consent for field FD-1 expired"):
        detecting.log_sweep(store, fid, "Rue", "2027-07-02T09:00:00Z", 60, 30)
    with pytest.raises(ConflictError, match="expired"):
        detecting.record_find(store, fid, "Rue", "coin", "2027-07-02T10:00:00Z", 500)
    store.transition("detecting_fields", fid, "withdrawn")
    with pytest.raises(ConflictError, match="is withdrawn"):
        detecting.log_sweep(store, fid, "Rue", "2027-01-10T09:00:00Z", 60, 30)


def test_cumulative_coverage_cannot_exceed_field(store: Store) -> None:
    field = detecting.add_field(store, "FD-2", "Bexley", 400, "Sam Ash", EXPIRY)
    fid = int(field["id"])
    first = detecting.log_sweep(store, fid, "Rue", "2027-01-10T09:00:00Z", 60, 30)
    assert first["coverage_m2"] == 345
    assert first["field_coverage_bp"] == 8_625
    with pytest.raises(ConflictError, match="would cover 690 of 400"):
        detecting.log_sweep(store, fid, "Rue", "2027-01-11T09:00:00Z", 60, 30)
    # A short sweep inside the remaining strip still fits.
    second = detecting.log_sweep(store, fid, "Rue", "2027-01-11T09:00:00Z", 9, 30)
    assert second["coverage_m2"] == 51
    assert second["field_coverage_bp"] == 9_900


def test_treasure_find_starts_declared_with_share(store: Store) -> None:
    field = detecting.add_field(store, "FD-3", "Crayford", 5_000, "Jo Elm", EXPIRY)
    fid = int(field["id"])
    hoard = detecting.record_find(store, fid, "Rue", "hoard", "2027-01-12T09:00:00Z", 10_001)
    assert hoard["status"] == "declared"
    assert hoard["landowner_share_cents"] == 5_001
    assert hoard["finder_share_cents"] == 5_000
    coin = detecting.record_find(store, fid, "Rue", "coin", "2027-01-12T10:00:00Z", 10_001)
    assert coin["status"] == "recorded"
    assert coin["landowner_share_cents"] == 2_500
    # A hand-written row cannot invent its share.
    with pytest.raises(ValidationError, match="landowner_share_cents must be the computed"):
        store.add(
            "detecting_finds",
            field_id=fid,
            finder_name="Rue",
            kind="coin",
            found_at="2027-01-12T11:00:00Z",
            value_cents=10_001,
            landowner_share_cents=1,
        )


def test_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    field = detecting.add_field(store, "FD-4", "Dartford", 5_000, "Al Fir", EXPIRY)
    fid = int(field["id"])
    detecting.log_sweep(store, fid, "Rue", "2027-01-10T09:00:00Z", 60, 30)
    detecting.record_find(store, fid, "Rue", "artefact", "2027-01-10T10:00:00Z", 4_000)
    summary = detecting.detecting_summary(store, JAN, FEB)
    assert summary["fields"] == 1
    assert summary["coverage_m2"] == 345
    assert summary["value_cents"] == 4_000
    assert summary["landowner_share_cents"] == 2_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "detecting fields")
    require_permission(ctx_factory("viewer").actor, "detecting quote")
    require_permission(ctx_factory("operator").actor, "detecting sweep")
    require_permission(ctx_factory("manager").actor, "detecting summary")
