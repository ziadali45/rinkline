"""Music licensing: fee bands, track reporting, volume suspension.

The service layer is exercised directly with typed values, and the
CLI handlers through the same fixtures, so a rule cannot pass in
one layer and fail in the other. Dates are explicit throughout;
nothing here depends on the day the suite happens to run.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import music_licensing as music
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def licence(ctx: Ctx, reference: str = "MUS-1") -> Record:
    return music.add_licence(
        ctx("manager"),
        {
            "kind": "both",
            "capacity": "250",
            "fee_cents": "24000",
            "starts_at": "2027-01-01T00:00:00Z",
            "expires_at": "2028-01-01T00:00:00Z",
            "reference": reference,
        },
    )


def playlist(ctx: Ctx, licence_id: int, minutes: int = 120) -> Record:
    return music.log_playlist(
        ctx("operator"),
        {
            "licence_id": str(licence_id),
            "played_at": "2027-06-01T18:00:00Z",
            "session_ref": "PUB-2",
            "tracks": "32",
            "minutes": str(minutes),
        },
    )


def track(ctx: Ctx, licence_id: int, playlist_id: int, **over: str) -> Record:
    values = {
        "licence_id": str(licence_id),
        "playlist_id": str(playlist_id),
        "title": "Ice Ice Baby",
        "artist": "Vanilla Ice",
        "isrc": "USCA19900001",
        "seconds": "257",
        "played_at": "2027-06-01T18:04:00Z",
    }
    values.update(over)
    return music.log_track(ctx("operator"), values)


def test_fee_bands_exact_at_every_boundary() -> None:
    assert music.licence_fee_cents(1) == 12000
    assert music.licence_fee_cents(100) == 12000
    assert music.licence_fee_cents(101) == 24000
    assert music.licence_fee_cents(300) == 24000
    assert music.licence_fee_cents(301) == 42000
    assert music.licence_fee_cents(600) == 42000
    assert music.licence_fee_cents(601) == 75000
    assert music.licence_fee_cents(10_000) == 75000
    with pytest.raises(ValidationError, match="at least 1"):
        music.licence_fee_cents(0)


def test_track_value_is_exact_cents_never_rounded_up() -> None:
    assert music.track_value_cents("both", 60) == 15
    assert music.track_value_cents("both", 257) == 64
    assert music.track_value_cents("prs", 59) == 8
    assert music.track_value_cents("royalty_free", 3600) == 0
    with pytest.raises(ValidationError, match="unknown licence kind"):
        music.track_value_cents("spotify", 60)
    assert music.licence_days_left("2028-01-01T00:00:00Z", "2027-12-02T00:00:00Z") == 30


def test_wrong_fee_and_expired_playlist_refused(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="band fee 24000"):
        music.add_licence(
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
        music.log_playlist(
            ctx_factory("operator"),
            {
                "licence_id": str(row["id"]),
                "played_at": "2028-02-01T18:00:00Z",
                "session_ref": "PUB-1",
                "tracks": "30",
                "minutes": "120",
            },
        )


def test_track_seconds_reconcile_with_playlist_minutes(ctx_factory: Ctx) -> None:
    row = licence(ctx_factory)
    played = playlist(ctx_factory, int(row["id"]), minutes=5)
    entry = track(ctx_factory, int(row["id"]), int(played["id"]), seconds="257")
    assert entry["isrc"] == "USCA19900001"
    with pytest.raises(ValidationError, match="pass the playlist minutes"):
        track(ctx_factory, int(row["id"]), int(played["id"]), seconds="44", title="Overflow")
    with pytest.raises(ValidationError, match="invalid format"):
        track(ctx_factory, int(row["id"]), int(played["id"]), isrc="not-an-isrc", seconds="10")
    other = licence(ctx_factory, reference="MUS-9")
    with pytest.raises(ValidationError, match="does not match"):
        track(ctx_factory, int(other["id"]), int(played["id"]), seconds="10")


def test_society_report_counts_unidentified_tracks(ctx_factory: Ctx, store: Store) -> None:
    row = licence(ctx_factory)
    played = playlist(ctx_factory, int(row["id"]))
    track(ctx_factory, int(row["id"]), int(played["id"]))
    track(
        ctx_factory,
        int(row["id"]),
        int(played["id"]),
        title="Local Anthem",
        artist="Rink Choir",
        isrc="",
        seconds="180",
        played_at="2027-06-01T18:09:00Z",
    )
    report = music.society_report(
        store, datetime(2027, 6, 1, tzinfo=UTC), datetime(2027, 7, 1, tzinfo=UTC)
    )
    assert report["tracks_reported"] == 2
    assert report["seconds_reported"] == 437
    assert report["minutes_reported"] == 7
    assert report["distinct_artists"] == 2
    assert report["unidentified_tracks"] == 1
    assert report["value_cents"] == 64 + 45
    assert report["by_licence_kind"]["both"] == 2
    assert report["by_licence_kind"]["prs"] == 0


def test_expiring_licences_use_explicit_horizon(ctx_factory: Ctx, store: Store) -> None:
    licence(ctx_factory)
    rows = music.expiring_licences(store, datetime(2027, 12, 15, tzinfo=UTC), 60)
    assert len(rows) == 1
    assert rows[0]["days_left"] == 17
    assert rows[0]["renewal_fee_cents"] == 24000
    assert music.expiring_licences(store, datetime(2027, 6, 1, tzinfo=UTC), 60) == []
    with pytest.raises(ValidationError, match="0-365"):
        music.expiring_licences(store, datetime(2027, 6, 1, tzinfo=UTC), 400)


def test_volume_suspension_and_summary(ctx_factory: Ctx) -> None:
    row = licence(ctx_factory)
    playlist(ctx_factory, int(row["id"]))
    entry: Record = {}
    for hour in ("18:30", "19:30", "20:30"):
        entry = music.volume(
            ctx_factory("operator"),
            {
                "licence_id": str(row["id"]),
                "recorded_at": f"2027-06-01T{hour}:00Z",
                "level_tenths_db": "900",
            },
        )
    assert entry["suspended"] is True
    assert entry["over_cap_readings"] == 3
    report = music.summary(
        ctx_factory("manager"),
        {"from": "2027-06-01T00:00:00Z", "to": "2027-07-01T00:00:00Z", "sessions_with_music": "3"},
    )
    assert report["compliance_gaps"] == 2
    assert report["licences_suspended"] == 1
    assert report["licences_by_status"] == {"active": 0, "suspended": 1, "expired": 0}
    assert report["next_expiry_at"] is None


def test_sensitive_music_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("music reinstate", "music tracks", "music track-report", "music expiring"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("operator").actor, "music track-log")
    require_permission(ctx_factory("viewer").actor, "music catalogue")
