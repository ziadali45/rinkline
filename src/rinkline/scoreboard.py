"""Scoreboard and displays: content slots, brightness, faults.

Rules unique to this slice:
- One display shows one thing at a time: content slots on the
  same display may not overlap, and a safety message slot
  pre-empts everything — scheduling anything over a safety slot
  refuses, while a safety slot may be scheduled over ordinary
  content, which it truncates in the playlist report.
- Brightness is in whole nits with a cap by display kind, because
  a concourse screen at rink-side brightness blinds the goalie:
  the cap is enforced when the display is registered and when a
  slot asks for a brightness override.
- Slots are bounded in length by kind (a sponsor sting is short,
  a fixture list may run long) and must sit inside the display's
  powered window for the day they start.
- Faults take a display dark; a dark display accepts no new
  slots until restored, and the summary counts dark minutes from
  fault report to restore.
- Playlist and display register are viewer-safe. Scheduling needs
  an operator; registering displays and fault closure need a
  manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

DISPLAY_KINDS = ("centre_hung", "rink_side", "concourse", "box_office")
BRIGHTNESS_CAP_NITS = {
    "centre_hung": 6_000,
    "rink_side": 4_000,
    "concourse": 1_500,
    "box_office": 800,
}
CONTENT_KINDS = ("score", "sponsor", "fixture_list", "safety", "replay", "announcement")
MAX_SLOT_MINUTES = {
    "score": 240,
    "sponsor": 5,
    "fixture_list": 120,
    "safety": 60,
    "replay": 10,
    "announcement": 15,
}


def _validate_display(_store: Store, values: Record) -> None:
    cap = BRIGHTNESS_CAP_NITS[str(values["kind"])]
    if int(values["brightness_nits"]) > cap:
        raise ValidationError(
            f"a {values['kind']} display caps at {cap} nits: {values['brightness_nits']}"
        )
    powered_from = int(values["powered_from_hour"])
    powered_to = int(values["powered_to_hour"])
    if not 0 <= powered_from < powered_to <= 24:
        raise ValidationError("powered window must be hours 0-24, from before to")


def _validate_slot(store: Store, values: Record) -> None:
    display = store.get("displays", int(values["display_id"]))
    if values["status"] == "scheduled" and display["status"] != "online":
        raise ConflictError(f"display {display['code']} is {display['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "content slot")
    span = minutes_between(starts, ends)
    limit = MAX_SLOT_MINUTES[str(values["kind"])]
    if span > limit:
        raise ValidationError(f"a {values['kind']} slot runs at most {limit} minutes")
    if starts.hour < int(display["powered_from_hour"]) or (
        ends.hour > int(display["powered_to_hour"])
        or (ends.hour == int(display["powered_to_hour"]) and ends.minute > 0)
    ):
        raise ValidationError("slot sits outside the display's powered window")
    override = values.get("brightness_override_nits")
    if override is not None and int(override) > BRIGHTNESS_CAP_NITS[str(display["kind"])]:
        raise ValidationError("brightness override passes the display cap")
    for other in store.list("content_slots", where={"display_id": display["id"]}):
        if other["status"] != "scheduled" or values.get("id") == other["id"]:
            continue
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        if starts < other_end and other_start < ends:
            if str(values["kind"]) == "safety" and str(other["kind"]) != "safety":
                continue  # safety pre-empts ordinary content
            raise ConflictError(f"overlaps slot #{other['id']} ({other['kind']})")


DISPLAY_SPEC = Spec(
    table="displays",
    fields=(
        text("code", max_length=24),
        text("kind", choices=DISPLAY_KINDS),
        count("width_mm", minimum=100, maximum=30_000),
        count("height_mm", minimum=100, maximum=15_000),
        count("brightness_nits", minimum=1, maximum=20_000),
        count("powered_from_hour", maximum=23, default=6),
        count("powered_to_hour", minimum=1, maximum=24, default=23),
        status("online", ("online", "dark", "retired")),
    ),
    unique=("code",),
    transitions={"online": ("dark", "retired"), "dark": ("online", "retired")},
    validate=_validate_display,
)

SLOT_SPEC = Spec(
    table="content_slots",
    fields=(
        ref("display_id"),
        text("kind", choices=CONTENT_KINDS),
        text("title", max_length=80),
        stamp("starts_at"),
        stamp("ends_at"),
        count("brightness_override_nits", minimum=1, maximum=20_000, required=False),
        status("scheduled", ("scheduled", "aired", "cancelled")),
    ),
    transitions={"scheduled": ("aired", "cancelled")},
    validate=_validate_slot,
)

FAULT_SPEC = Spec(
    table="display_faults",
    fields=(
        ref("display_id"),
        stamp("reported_at"),
        text("symptom", max_length=120),
        stamp("restored_at", required=False),
        status("open", ("open", "restored")),
    ),
    transitions={"open": ("restored",)},
)

SPECS = {spec.table: spec for spec in (DISPLAY_SPEC, SLOT_SPEC, FAULT_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Display kinds, brightness caps, slot limits; viewer-safe."""
    return {
        "display_kinds": list(DISPLAY_KINDS),
        "brightness_cap_nits": dict(BRIGHTNESS_CAP_NITS),
        "content_kinds": list(CONTENT_KINDS),
        "max_slot_minutes": dict(MAX_SLOT_MINUTES),
    }


add_display = commands.creator(
    "displays",
    (
        "code",
        "kind",
        "width_mm",
        "height_mm",
        "brightness_nits",
        "powered_from_hour",
        "powered_to_hour",
    ),
)
list_displays = commands.lister("displays", order="code", filters=("kind", "status"))


@commands.options("display_id", "kind", "title", "starts_at", "ends_at", "brightness_override_nits")
def schedule(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "display_id": commands.require_int(args, "display_id"),
        "kind": commands.require(args, "kind"),
        "title": commands.require(args, "title"),
        "starts_at": commands.require(args, "starts_at"),
        "ends_at": commands.require(args, "ends_at"),
    }
    if args.get("brightness_override_nits"):
        values["brightness_override_nits"] = commands.require_int(args, "brightness_override_nits")
    return ctx.store.create("content_slots", values)


@commands.options("display_id", "at")
def playlist(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """What a display shows on the day containing an instant."""
    at = commands.require_date(args, "at")
    display = ctx.store.get("displays", commands.require_int(args, "display_id"))
    rows: list[Record] = []
    for row in ctx.store.list(
        "content_slots", where={"display_id": display["id"]}, order="starts_at"
    ):
        starts = parse_ts(str(row["starts_at"]))
        if row["status"] == "cancelled" or starts.date() != at.date():
            continue
        rows.append(row)
    safety = [row for row in rows if row["kind"] == "safety"]
    for row in rows:
        row["pre_empted"] = any(
            row["kind"] != "safety"
            and parse_ts(str(row["starts_at"])) < parse_ts(str(safe["ends_at"]))
            and parse_ts(str(safe["starts_at"])) < parse_ts(str(row["ends_at"]))
            for safe in safety
        )
    return rows


@commands.options("id", "at")
def mark_aired(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "content_slots", args, ("scheduled",), "slot #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["ends_at"])):
        raise ConflictError("slot has not finished airing yet")
    return ctx.store.transition("content_slots", int(entry["id"]), "aired")


@commands.options("id", "at")
def cancel_slot(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "content_slots", args, ("scheduled",), "slot #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(entry["starts_at"])):
        raise ConflictError("slot has started; let it air or pre-empt with safety")
    return ctx.store.transition("content_slots", int(entry["id"]), "cancelled")


@commands.options("display_id", "reported_at", "symptom")
def report_fault(ctx: commands.Context, args: commands.Args) -> Record:
    with ctx.store.transaction():
        display = ctx.store.get("displays", commands.require_int(args, "display_id"))
        if display["status"] == "retired":
            raise ConflictError(f"display {display['code']} is retired")
        fault = ctx.store.create(
            "display_faults",
            {
                "display_id": int(display["id"]),
                "reported_at": commands.require(args, "reported_at"),
                "symptom": commands.require(args, "symptom"),
            },
        )
        if display["status"] == "online":
            ctx.store.transition("displays", int(display["id"]), "dark")
        return fault


@commands.options("id", "at")
def restore(ctx: commands.Context, args: commands.Args) -> Record:
    fault = commands.get_guarded(ctx, "display_faults", args, ("open",), "fault #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(fault["reported_at"])):
        raise ValidationError("restore is before the fault was reported")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "display_faults", int(fault["id"]), "restored", {"restored_at": args["at"]}
        )
        display = ctx.store.get("displays", int(fault["display_id"]))
        still_open = [
            row
            for row in ctx.store.list("display_faults", where={"display_id": display["id"]})
            if row["status"] == "open"
        ]
        if display["status"] == "dark" and not still_open:
            ctx.store.transition("displays", int(display["id"]), "online")
        return done


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    slots = commands.window_rows(ctx.store, "content_slots", "starts_at", args)
    faults = commands.window_rows(ctx.store, "display_faults", "reported_at", args)
    dark_minutes = 0
    for fault in faults:
        if fault["restored_at"]:
            dark_minutes += round(
                minutes_between(
                    parse_ts(str(fault["reported_at"])), parse_ts(str(fault["restored_at"]))
                )
            )
    by_kind: dict[str, int] = {}
    for row in slots:
        by_kind[str(row["kind"])] = by_kind.get(str(row["kind"]), 0) + 1
    return {
        "slots": len(slots),
        "slots_by_kind": by_kind,
        "slots_by_status": commands.by_status(slots),
        "faults": len(faults),
        "dark_minutes": dark_minutes,
        "displays_dark": ctx.store.count("displays", where={"status": "dark"}),
    }


COMMANDS = (
    commands.cmd("scoreboard catalogue", "Display kinds and caps.", catalogue),
    commands.cmd("scoreboard display-add", "Add a display (manager).", add_display),
    commands.cmd("scoreboard displays", "List displays.", list_displays),
    commands.cmd("scoreboard schedule", "Schedule a content slot.", schedule),
    commands.cmd("scoreboard playlist", "A display's day playlist.", playlist),
    commands.cmd("scoreboard aired", "Mark a slot aired.", mark_aired),
    commands.cmd("scoreboard cancel", "Cancel a future slot.", cancel_slot),
    commands.cmd("scoreboard fault", "Report a display fault.", report_fault),
    commands.cmd("scoreboard restore", "Restore a dark display (manager).", restore),
    commands.cmd("scoreboard summary", "Slot and fault totals (manager).", summary),
)
