"""Music licensing: what played, under which licence, how loud.

Rules unique to this slice:
- Public sessions play music under licence; the licence fee is
  banded by capacity and the band is computed from the sheet
  capacity the operator supplies, never chosen to be cheaper.
- Playlists are logged per session with track counts and minutes;
  a session with music but no playlist log is a compliance gap
  in the summary, because the collecting society audits logs.
- Volume at the boundary of the ice is capped in decibel tenths;
  a reading over the cap during a session is recorded against
  that session and three over-cap readings suspend amplified
  music until a manager reviews.
- Licence expiry is explicit: playing under an expired licence
  at the session date is refused when the session is logged.
- Licence bands are viewer-safe. Playlist logs need an operator;
  licences, suspension lift, and summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

LICENCE_KINDS = ("prs", "ppl", "both", "royalty_free")
CAPACITY_BANDS = ((100, 12_000), (300, 24_000), (600, 42_000), (10_000, 75_000))
VOLUME_CAP_TENTHS_DB = 850
SUSPEND_AFTER_READINGS = 3


def licence_fee_cents(capacity: int) -> int:
    """Annual fee band from capacity; first band that fits applies."""
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    for limit, fee in CAPACITY_BANDS:
        if capacity <= limit:
            return fee
    raise ValidationError("capacity passes the largest licence band")


def _validate_licence(_store: Store, values: Record) -> None:
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["starts_at"])):
        raise ValidationError("licence expires_at must be after starts_at")
    expected = licence_fee_cents(int(values["capacity"]))
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the band fee {expected}")


def _validate_playlist(store: Store, values: Record) -> None:
    licence = store.get("music_licences", int(values["licence_id"]))
    played = parse_ts(str(values["played_at"]))
    if played >= parse_ts(str(licence["expires_at"])) and "id" not in values:
        raise ConflictError("licence is expired at the session date")
    if licence["status"] == "suspended" and "id" not in values:
        raise ConflictError("amplified music is suspended pending review")


LICENCE_SPEC = Spec(
    table="music_licences",
    fields=(
        text("kind", choices=LICENCE_KINDS),
        count("capacity", minimum=1, maximum=10_000),
        money("fee_cents"),
        stamp("starts_at"),
        stamp("expires_at"),
        text("reference", max_length=60),
        status("active", ("active", "suspended", "expired")),
    ),
    unique=("reference",),
    transitions={"active": ("suspended", "expired"), "suspended": ("active", "expired")},
    validate=_validate_licence,
)

PLAYLIST_SPEC = Spec(
    table="music_playlists",
    fields=(
        ref("licence_id"),
        stamp("played_at"),
        text("session_ref", max_length=60),
        count("tracks", minimum=1, maximum=10_000),
        count("minutes", minimum=1, maximum=10_000),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_playlist,
)

VOLUME_SPEC = Spec(
    table="music_volume_readings",
    fields=(
        ref("licence_id"),
        stamp("recorded_at"),
        count("level_tenths_db", minimum=200, maximum=1400),
        text("verdict", choices=("within", "over_cap")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (LICENCE_SPEC, PLAYLIST_SPEC, VOLUME_SPEC)}

catalogue = commands.catalogue_of(
    licence_kinds=LICENCE_KINDS,
    volume_cap_tenths_db=VOLUME_CAP_TENTHS_DB,
    capacity_bands=[list(band) for band in CAPACITY_BANDS],
)
add_licence = commands.creator(
    "music_licences", ("kind", "capacity", "fee_cents", "starts_at", "expires_at", "reference")
)
list_licences = commands.lister("music_licences", order="expires_at", filters=("status",))
log_playlist = commands.creator(
    "music_playlists", ("licence_id", "played_at", "session_ref", "tracks", "minutes")
)


@commands.options("licence_id", "recorded_at", "level_tenths_db")
def volume(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a volume reading; repeated over-cap suspends music."""
    licence = ctx.store.get("music_licences", commands.require_int(args, "licence_id"))
    commands.require_date(args, "recorded_at")
    level = commands.require_int(args, "level_tenths_db")
    verdict = "over_cap" if level > VOLUME_CAP_TENTHS_DB else "within"
    with ctx.store.transaction():
        entry = ctx.store.create(
            "music_volume_readings",
            {
                "licence_id": licence["id"],
                "recorded_at": args["recorded_at"],
                "level_tenths_db": level,
                "verdict": verdict,
            },
        )
        over = ctx.store.count(
            "music_volume_readings",
            where={"licence_id": licence["id"], "verdict": "over_cap", "status": "recorded"},
        )
        entry["over_cap_readings"] = over
        entry["suspended"] = over >= SUSPEND_AFTER_READINGS
        if entry["suspended"] and licence["status"] == "active":
            ctx.store.transition("music_licences", int(licence["id"]), "suspended")
    return entry


@commands.options("id", "at")
def reinstate(ctx: commands.Context, args: commands.Args) -> Record:
    """Reinstate amplified music after review (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition("music_licences", commands.require_int(args, "id"), "active")


@commands.options("capacity")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Licence fee band for a capacity, exact cents."""
    capacity = commands.require_int(args, "capacity")
    return {"capacity": capacity, "fee_cents": licence_fee_cents(capacity)}


@commands.options("from", "to", "sessions_with_music")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Playlist compliance and volume record (manager)."""
    playlists = commands.window_rows(
        ctx.store, "music_playlists", "played_at", args, status="recorded"
    )
    readings = commands.window_rows(
        ctx.store, "music_volume_readings", "recorded_at", args, status="recorded"
    )
    licences = ctx.store.list("music_licences")
    sessions = commands.optional_int(args, "sessions_with_music", len(playlists))
    return {
        "playlists_logged": len(playlists),
        "sessions_with_music": sessions,
        "compliance_gaps": max(0, sessions - len(playlists)),
        "tracks": commands.total_cents(playlists, "tracks"),
        "minutes": commands.total_cents(playlists, "minutes"),
        "over_cap_readings": commands.count_where(readings, "verdict", "over_cap"),
        "licences_active": commands.count_where(licences, "status", "active"),
        "licences_suspended": commands.count_where(licences, "status", "suspended"),
        "fees_cents": commands.total_cents(licences, "fee_cents"),
    }


COMMANDS = (
    commands.cmd("music catalogue", "Licence kinds and volume cap.", catalogue),
    commands.cmd("music quote", "Fee band for a capacity.", quote),
    commands.cmd("music licences", "List licences.", list_licences),
    commands.cmd("music licence-add", "Add a licence (manager).", add_licence),
    commands.cmd("music log", "Log a session playlist.", log_playlist),
    commands.cmd("music volume", "Record a volume reading.", volume),
    commands.cmd("music reinstate", "Reinstate music (manager).", reinstate),
    commands.cmd("music summary", "Licensing summary (manager).", summary),
)
