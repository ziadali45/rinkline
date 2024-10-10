"""Music licensing: fee bands, expiry, volume suspension."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import music_licensing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def licence(ctx: Ctx) -> Record:
    return music_licensing.add_licence(
        ctx("manager"),
        {
            "kind": "both",
            "capacity": "250",
            "fee_cents": "24000",
            "starts_at": "2027-01-01T00:00:00Z",
            "expires_at": "2028-01-01T00:00:00Z",
            "reference": "MUS-1",
        },
    )


def test_fee_bands_exact() -> None:
    assert music_licensing.licence_fee_cents(100) == 12000
    assert music_licensing.licence_fee_cents(101) == 24000
    assert music_licensing.licence_fee_cents(600) == 42000
    assert music_licensing.licence_fee_cents(601) == 75000


def test_wrong_fee_and_expired_playlist_refused(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="band fee 24000"):
        music_licensing.add_licence(
            ctx_factory("manager"),
            {
                "kind": "prs",
                "capacity": "250",
                "fee_cents": "12000",
                "starts_at": "2027-01-01T00:00:00Z",
                "expires_at": "2028-01-01T00:00:00Z",
                "reference": "MUS-2",
            },
        )
    row = licence(ctx_factory)
    with pytest.raises(ConflictError, match="expired"):
        music_licensing.log_playlist(
            ctx_factory("operator"),
            {
                "licence_id": str(row["id"]),
                "played_at": "2028-02-01T18:00:00Z",
                "session_ref": "PUB-1",
                "tracks": "30",
                "minutes": "120",
            },
        )


def test_volume_suspension_and_summary(ctx_factory: Ctx) -> None:
    row = licence(ctx_factory)
    music_licensing.log_playlist(
        ctx_factory("operator"),
        {
            "licence_id": str(row["id"]),
            "played_at": "2027-06-01T18:00:00Z",
            "session_ref": "PUB-2",
            "tracks": "32",
            "minutes": "120",
        },
    )
    for hour in ("18:30", "19:30", "20:30"):
        entry = music_licensing.volume(
            ctx_factory("operator"),
            {
                "licence_id": str(row["id"]),
                "recorded_at": f"2027-06-01T{hour}:00Z",
                "level_tenths_db": "900",
            },
        )
    assert entry["suspended"] is True
    report = music_licensing.summary(
        ctx_factory("manager"),
        {"from": "2027-06-01T00:00:00Z", "to": "2027-07-01T00:00:00Z", "sessions_with_music": "3"},
    )
    assert report["compliance_gaps"] == 2
    assert report["licences_suspended"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "music reinstate")
