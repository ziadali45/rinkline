"""Music licensing: what played, under which licence, how loud.

Rules unique to this slice:
- Public sessions play music under licence; the licence fee is
  banded by capacity and the band is computed from the sheet
  capacity the operator supplies, never chosen to be cheaper.
  The stored fee must equal the band fee exactly, in cents, or
  the licence row is refused inside the creating transaction.
- Playlists are logged per session with track counts and minutes;
  a session with music but no playlist log is a compliance gap
  in the summary, because the collecting society audits logs.
- Individual tracks are reported with title, artist, and exact
  seconds. An ISRC, when supplied, must be a real twelve
  character code; a track without one is counted as unidentified
  in the society report rather than silently dropped, because
  unidentified plays are exactly what an audit queries.
- Track seconds must reconcile with the playlist minutes they
  belong to: reported seconds may not pass the logged minutes
  converted to seconds, so a report cannot invent airtime.
- Volume at the boundary of the ice is capped in decibel tenths;
  a reading over the cap during a session is recorded against
  that session and three over-cap readings suspend amplified
  music until a manager reviews. The suspension lands in the
  same transaction as the third reading, never as a later sweep.
- Licence expiry is explicit: playing under an expired licence
  at the session date is refused when the session is logged, and
  the expiring list is driven by an explicit ``--at`` date plus a
  bounded horizon, never by a hidden clock.
- The service functions below take a store and typed values, so
  the rules are testable without CLI argument strings; the CLI
  handlers only parse, delegate, and return. Validation that
  needs the database runs inside the store transaction.
- Licence bands are viewer-safe. Playlist and track logs need an
  operator; licences, the track register, suspension lift, the
  society report, and summary need a manager, because titles and
  fees are commercial terms, not public information.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.music_licensing_services import (
    CAPACITY_BANDS,
    ISRC_PATTERN,
    LICENCE_KINDS,
    LICENCE_SPEC,
    PLAYLIST_SPEC,
    RATE_CENTS_PER_MINUTE,
    RENEWAL_HORIZON_DAYS,
    SPECS,
    SUSPEND_AFTER_READINGS,
    TRACK_SPEC,
    VOLUME_CAP_TENTHS_DB,
    VOLUME_SPEC,
    expiring_licences,
    licence_days_left,
    licence_fee_cents,
    licensing_summary,
    record_volume,
    society_report,
    track_value_cents,
)
from rinkline.store import Record

__all__ = [
    "CAPACITY_BANDS",
    "COMMANDS",
    "ISRC_PATTERN",
    "LICENCE_KINDS",
    "LICENCE_SPEC",
    "PLAYLIST_SPEC",
    "RATE_CENTS_PER_MINUTE",
    "RENEWAL_HORIZON_DAYS",
    "SPECS",
    "SUSPEND_AFTER_READINGS",
    "TRACK_SPEC",
    "VOLUME_CAP_TENTHS_DB",
    "VOLUME_SPEC",
    "expiring_licences",
    "licence_days_left",
    "licence_fee_cents",
    "licensing_summary",
    "record_volume",
    "society_report",
    "track_value_cents",
]

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    licence_kinds=LICENCE_KINDS,
    volume_cap_tenths_db=VOLUME_CAP_TENTHS_DB,
    capacity_bands=[list(band) for band in CAPACITY_BANDS],
    rate_cents_per_minute=dict(RATE_CENTS_PER_MINUTE),
)
add_licence = commands.creator(
    "music_licences", ("kind", "capacity", "fee_cents", "starts_at", "expires_at", "reference")
)
list_licences = commands.lister("music_licences", order="expires_at", filters=("status",))
log_playlist = commands.creator(
    "music_playlists", ("licence_id", "played_at", "session_ref", "tracks", "minutes")
)
log_track = commands.creator(
    "music_track_reports",
    ("licence_id", "playlist_id", "title", "artist", "isrc", "seconds", "played_at"),
)
list_tracks = commands.lister(
    "music_track_reports", order="played_at", filters=("status",), int_filters=("licence_id",)
)
reinstate = commands.dated_transitioner("music_licences", "active")


@commands.options("licence_id", "recorded_at", "level_tenths_db")
def volume(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a volume reading; repeated over-cap suspends music."""
    commands.require_date(args, "recorded_at")
    return record_volume(
        ctx.store,
        commands.require_int(args, "licence_id"),
        args["recorded_at"],
        commands.require_int(args, "level_tenths_db"),
    )


@commands.options("capacity")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Licence fee band for a capacity, exact cents."""
    capacity = commands.require_int(args, "capacity")
    return {"capacity": capacity, "fee_cents": licence_fee_cents(capacity)}


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Licences expiring inside an explicit horizon (manager)."""
    at, days, _until = commands.horizon(args, default_days=RENEWAL_HORIZON_DAYS)
    return expiring_licences(ctx.store, at, days)


@commands.options("from", "to")
def track_report(ctx: commands.Context, args: commands.Args) -> Record:
    """Society report: reported airtime and value (manager)."""
    start, end = commands.date_window(args)
    return society_report(ctx.store, start, end)


@commands.options("from", "to", "sessions_with_music")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Playlist compliance and volume record (manager)."""
    start, end = commands.date_window(args)
    sessions = (
        commands.require_int(args, "sessions_with_music") if "sessions_with_music" in args else None
    )
    return licensing_summary(ctx.store, start, end, sessions)


COMMANDS = commands.registry(
    "music",
    ("catalogue", "Licence kinds and volume cap.", catalogue),
    ("quote", "Fee band for a capacity.", quote),
    ("licences", "List licences.", list_licences),
    ("licence-add", "Add a licence (manager).", add_licence),
    ("log", "Log a session playlist.", log_playlist),
    ("track-log", "Log a reported track.", log_track),
    ("tracks", "List reported tracks (manager).", list_tracks),
    ("track-report", "Society track report (manager).", track_report),
    ("expiring", "Licences expiring soon (manager).", expiring),
    ("volume", "Record a volume reading.", volume),
    ("reinstate", "Reinstate music (manager).", reinstate),
    ("summary", "Licensing summary (manager).", summary),
)
