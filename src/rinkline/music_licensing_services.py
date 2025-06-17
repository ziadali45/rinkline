"""Service layer for music licensing: specs, fees, and reports.

Split from ``music_licensing`` so the declarative and
transactional half reads separately from the CLI wiring;
``music_licensing`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

LICENCE_KINDS = ("prs", "ppl", "both", "royalty_free")
CAPACITY_BANDS = ((100, 12_000), (300, 24_000), (600, 42_000), (10_000, 75_000))
VOLUME_CAP_TENTHS_DB = 850
SUSPEND_AFTER_READINGS = 3
ISRC_PATTERN = r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}"
RENEWAL_HORIZON_DAYS = 60
# Society reporting values a reported minute by licence kind, in
# exact cents per minute, so the report total is reproducible.
RATE_CENTS_PER_MINUTE = {"prs": 9, "ppl": 7, "both": 15, "royalty_free": 0}


def licence_fee_cents(capacity: int) -> int:
    """Annual fee band from capacity; first band that fits applies."""
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    for limit, fee in CAPACITY_BANDS:
        if capacity <= limit:
            return fee
    raise ValidationError("capacity passes the largest licence band")


def track_value_cents(kind: str, seconds: int) -> int:
    """Society value of reported airtime, exact cents, floored.

    Seconds are converted at the kind's per-minute rate with
    integer arithmetic only; a partial cent is never rounded up,
    because the society pays on whole reported minutes.
    """
    if kind not in RATE_CENTS_PER_MINUTE:
        raise ValidationError(f"unknown licence kind {kind!r}")
    if seconds < 0:
        raise ValidationError("seconds must be at least 0")
    return RATE_CENTS_PER_MINUTE[kind] * seconds // 60


def licence_days_left(expires_at: str, at: str) -> int:
    """Whole days from an explicit date until licence expiry."""
    delta = parse_ts(expires_at, "expires_at") - parse_ts(at, "at")
    return delta.days


def _validate_licence(_store: Store, values: Record) -> None:
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["starts_at"])):
        raise ValidationError("licence expires_at must be after starts_at")
    expected = licence_fee_cents(int(values["capacity"]))
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the band fee {expected}")


def _validate_playlist(store: Store, values: Record) -> None:
    licence = store.get("music_licences", int(values["licence_id"]))
    played = parse_ts(str(values["played_at"]))
    if played >= parse_ts(str(licence["expires_at"])) and creating(values):
        raise ConflictError("licence is expired at the session date")
    if licence["status"] == "suspended" and creating(values):
        raise ConflictError("amplified music is suspended pending review")


def _validate_track(store: Store, values: Record) -> None:
    playlist = store.get("music_playlists", int(values["playlist_id"]))
    if int(playlist["licence_id"]) != int(values["licence_id"]):
        raise ValidationError("track licence does not match its playlist licence")
    siblings = store.list(
        "music_track_reports",
        where={"playlist_id": playlist["id"], "status": "recorded"},
    )
    reported = sum(int(row["seconds"]) for row in siblings if row["id"] != values.get("id"))
    if reported + int(values["seconds"]) > int(playlist["minutes"]) * 60:
        raise ValidationError("reported track seconds pass the playlist minutes")


LICENCE_SPEC = spec(
    "music_licences",
    kind=text(choices=LICENCE_KINDS),
    capacity=count(minimum=1, maximum=10_000),
    fee_cents=money(),
    starts_at=stamp(),
    expires_at=stamp(),
    reference=text(max_length=60),
    status=status("active", ("active", "suspended", "expired")),
    unique=("reference",),
    transitions={"active": ("suspended", "expired"), "suspended": ("active", "expired")},
    validate=_validate_licence,
)

PLAYLIST_SPEC = spec(
    "music_playlists",
    licence_id=ref(),
    played_at=stamp(),
    session_ref=text(max_length=60),
    tracks=count(minimum=1, maximum=10_000),
    minutes=count(minimum=1, maximum=10_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_playlist,
)

VOLUME_SPEC = spec(
    "music_volume_readings",
    licence_id=ref(),
    recorded_at=stamp(),
    level_tenths_db=count(minimum=200, maximum=1400),
    verdict=text(choices=("within", "over_cap")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

TRACK_SPEC = spec(
    "music_track_reports",
    licence_id=ref(),
    playlist_id=ref(),
    title=text(max_length=120),
    artist=text(max_length=120),
    isrc=text(max_length=12, required=False, pattern=ISRC_PATTERN),
    seconds=count(minimum=1, maximum=3600),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_track,
)

SPECS = {s.table: s for s in (LICENCE_SPEC, PLAYLIST_SPEC, VOLUME_SPEC, TRACK_SPEC)}


# -- service layer ---------------------------------------------------
def record_volume(store: Store, licence_id: int, recorded_at: str, level_tenths_db: int) -> Record:
    """Record a reading; the third over-cap suspends the licence.

    Reading, count, and suspension share one transaction, so a
    crash between them cannot leave music playing over the cap
    with the evidence recorded but the suspension missing.
    """
    licence = store.get("music_licences", licence_id)
    parse_ts(recorded_at, "recorded_at")
    verdict = "over_cap" if level_tenths_db > VOLUME_CAP_TENTHS_DB else "within"
    with store.transaction():
        entry = store.create(
            "music_volume_readings",
            {
                "licence_id": licence["id"],
                "recorded_at": recorded_at,
                "level_tenths_db": level_tenths_db,
                "verdict": verdict,
            },
        )
        over = store.count(
            "music_volume_readings",
            where={"licence_id": licence["id"], "verdict": "over_cap", "status": "recorded"},
        )
        entry["over_cap_readings"] = over
        entry["suspended"] = over >= SUSPEND_AFTER_READINGS
        if entry["suspended"] and licence["status"] == "active":
            store.transition("music_licences", int(licence["id"]), "suspended")
    return entry


def expiring_licences(store: Store, at: datetime, days: int) -> list[Record]:
    """Licences expiring in ``[at, at + days)``, renewal fee exact."""
    if not 0 <= days <= 365:
        raise ValidationError(f"days must be 0-365: {days}")
    until = at + timedelta(days=days)
    rows: list[Record] = []
    for licence in store.list("music_licences", order="expires_at"):
        expires = parse_ts(str(licence["expires_at"]))
        if licence["status"] != "expired" and at <= expires < until:
            rows.append(
                {
                    "reference": licence["reference"],
                    "kind": licence["kind"],
                    "expires_at": licence["expires_at"],
                    "days_left": licence_days_left(str(licence["expires_at"]), format_ts(at)),
                    "renewal_fee_cents": licence_fee_cents(int(licence["capacity"])),
                }
            )
    return rows


def society_report(store: Store, start: datetime, end: datetime) -> Record:
    """Reported airtime and its exact value over a half-open window."""
    tracks = store.window(start, end).rows("music_track_reports", "played_at", status="recorded")
    licences = {int(row["id"]): row for row in store.list("music_licences")}
    seconds = commands.total_cents(tracks, "seconds")
    return {
        "tracks_reported": len(tracks),
        "seconds_reported": seconds,
        "minutes_reported": seconds // 60,
        "distinct_artists": len({str(row["artist"]).lower() for row in tracks}),
        "unidentified_tracks": sum(1 for row in tracks if not row["isrc"]),
        "value_cents": sum(
            track_value_cents(str(licences[int(row["licence_id"])]["kind"]), int(row["seconds"]))
            for row in tracks
        ),
        "by_licence_kind": {
            kind: sum(1 for row in tracks if licences[int(row["licence_id"])]["kind"] == kind)
            for kind in LICENCE_KINDS
        },
    }


def licensing_summary(
    store: Store, start: datetime, end: datetime, sessions_with_music: int | None
) -> Record:
    """Playlist compliance, volume, and licence state for a window."""
    w = store.window(start, end)
    playlists = w.rows("music_playlists", "played_at", status="recorded")
    readings = w.rows("music_volume_readings", "recorded_at", status="recorded")
    tracks = w.rows("music_track_reports", "played_at", status="recorded")
    licences = store.list("music_licences")
    sessions = len(playlists) if sessions_with_music is None else sessions_with_music
    return {
        "playlists_logged": len(playlists),
        "sessions_with_music": sessions,
        "compliance_gaps": max(0, sessions - len(playlists)),
        "tracks": commands.total_cents(playlists, "tracks"),
        "minutes": commands.total_cents(playlists, "minutes"),
        "tracks_reported": len(tracks),
        "unidentified_tracks": sum(1 for row in tracks if not row["isrc"]),
        "over_cap_readings": commands.count_where(readings, "verdict", "over_cap"),
        "licences_by_status": commands.counts_by(
            licences, "status", ("active", "suspended", "expired")
        ),
        "licences_active": commands.count_where(licences, "status", "active"),
        "licences_suspended": commands.count_where(licences, "status", "suspended"),
        "fees_cents": commands.total_cents(licences, "fee_cents"),
        "next_expiry_at": min(
            (str(row["expires_at"]) for row in licences if row["status"] == "active"),
            default=None,
        ),
    }
