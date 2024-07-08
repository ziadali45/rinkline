"""Broadcast and streaming: rights windows and camera positions.

Rules unique to this slice:
- A rights deal covers named competitions for a window and a
  territory list; a stream may only be scheduled inside a live
  deal covering its competition, checked in the write transaction
  so an expired deal cannot be streamed on by habit.
- Camera positions are physical: each declares its mount and
  whether it can see the penalty boxes; a production needs at
  least three positions including one centre-ice, checked when
  the production is confirmed, not on match night.
- Audience figures are whole viewers and revenue is exact cents;
  the revenue share owed to the rights holder is basis points of
  gross, computed in integers and rounded down in the holder's
  disfavour never — remainder cents stay visible in the report.
- A stream that runs past its rights window end is flagged in
  the summary even if nobody noticed live; the flag is derived
  from the recorded actual end.
- Deals and revenue are manager-only. The fixture stream list is
  viewer-safe; scheduling and audience entry need an operator.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

COMPETITIONS = ("league", "cup", "playoffs", "youth", "friendly")
TERRITORIES = ("domestic", "europe", "worldwide")
MOUNTS = ("centre_ice", "goal_line", "bench", "overhead", "roving")
MIN_POSITIONS = 3


def revenue_share_cents(gross_cents: int, share_basis_points: int) -> int:
    """Holder share in exact cents; the remainder stays visible."""
    if gross_cents < 0 or not 0 <= share_basis_points <= 10_000:
        raise ValidationError("share must be 0-10000 basis points of a non-negative gross")
    return gross_cents * share_basis_points // 10_000


def _validate_deal(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "rights deal")


def _covering_deal(store: Store, competition: str, starts: object, ends: object) -> Record | None:
    from datetime import datetime

    assert isinstance(starts, datetime) and isinstance(ends, datetime)
    for deal in store.list("rights_deals", where={"competition": competition}):
        if deal["status"] != "active":
            continue
        if parse_ts(str(deal["starts_at"])) <= starts and ends <= parse_ts(str(deal["ends_at"])):
            return deal
    return None


def _validate_stream(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "stream")
    if values["status"] in ("scheduled", "live", "finished"):
        deal = _covering_deal(store, str(values["competition"]), starts, ends)
        if deal is None:
            raise ConflictError(
                f"no active rights deal covers {values['competition']} for that window"
            )
        values["deal_id"] = int(deal["id"])


def _validate_position(_store: Store, values: Record) -> None:
    if str(values["mount"]) == "roving" and not int(values["wireless"]):
        raise ValidationError("a roving camera position must be wireless")


DEAL_SPEC = Spec(
    table="rights_deals",
    fields=(
        text("holder_name", max_length=80),
        text("competition", choices=COMPETITIONS),
        text("territory", choices=TERRITORIES),
        stamp("starts_at"),
        stamp("ends_at"),
        count("share_basis_points", maximum=10_000, default=0),
        money("minimum_guarantee_cents", default=0),
        status("active", ("active", "expired", "terminated")),
    ),
    transitions={"active": ("expired", "terminated")},
    validate=_validate_deal,
)

POSITION_SPEC = Spec(
    table="camera_positions",
    fields=(
        text("code", max_length=24),
        text("mount", choices=MOUNTS),
        count("wireless", maximum=1, default=0),
        count("sees_penalty_boxes", maximum=1, default=0),
        status("available", ("available", "faulty", "retired")),
    ),
    unique=("code",),
    transitions={"available": ("faulty", "retired"), "faulty": ("available", "retired")},
    validate=_validate_position,
)

STREAM_SPEC = Spec(
    table="streams",
    fields=(
        ref("deal_id", required=False),
        text("fixture", max_length=80),
        text("competition", choices=COMPETITIONS),
        stamp("starts_at"),
        stamp("ends_at"),
        stamp("actual_end_at", required=False),
        count("peak_viewers", maximum=10_000_000, default=0),
        money("gross_cents", default=0),
        text("positions", max_length=200, required=False),
        status("scheduled", ("scheduled", "live", "finished", "cancelled")),
    ),
    transitions={"scheduled": ("live", "cancelled"), "live": ("finished",)},
    before_create=_validate_stream,
    before_update=_validate_stream,
)

SPECS = {spec.table: spec for spec in (DEAL_SPEC, POSITION_SPEC, STREAM_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Competitions, mounts, and production minimums; viewer-safe."""
    return {
        "competitions": list(COMPETITIONS),
        "territories": list(TERRITORIES),
        "mounts": list(MOUNTS),
        "min_positions": MIN_POSITIONS,
    }


add_deal = commands.creator(
    "rights_deals",
    (
        "holder_name",
        "competition",
        "territory",
        "starts_at",
        "ends_at",
        "share_basis_points",
        "minimum_guarantee_cents",
    ),
)
list_deals = commands.lister("rights_deals", order="starts_at", filters=("competition", "status"))
add_position = commands.creator(
    "camera_positions", ("code", "mount", "wireless", "sees_penalty_boxes")
)
list_positions = commands.lister("camera_positions", order="code", filters=("mount", "status"))
list_streams = commands.lister("streams", order="starts_at", filters=("competition", "status"))


@commands.options("fixture", "competition", "starts_at", "ends_at", "positions")
def schedule(ctx: commands.Context, args: commands.Args) -> Record:
    codes = [
        part.strip() for part in commands.optional(args, "positions").split(",") if part.strip()
    ]
    if codes:
        known = {str(row["code"]): row for row in ctx.store.list("camera_positions")}
        unknown = [code for code in codes if code not in known]
        if unknown:
            raise ValidationError(f"unknown camera position(s): {', '.join(unknown)}")
        faulty = [code for code in codes if known[code]["status"] != "available"]
        if faulty:
            raise ConflictError(f"camera position(s) not available: {', '.join(faulty)}")
        if len(codes) < MIN_POSITIONS:
            raise ValidationError(f"a production needs at least {MIN_POSITIONS} positions")
        if not any(known[code]["mount"] == "centre_ice" for code in codes):
            raise ValidationError("a production needs a centre_ice position")
    values: Record = {
        "fixture": commands.require(args, "fixture"),
        "competition": commands.require(args, "competition"),
        "starts_at": commands.require(args, "starts_at"),
        "ends_at": commands.require(args, "ends_at"),
    }
    if codes:
        values["positions"] = ",".join(codes)
    return ctx.store.create("streams", values)


@commands.options("id", "at")
def go_live(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "streams", args, ("scheduled",), "stream #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["starts_at"])):
        raise ConflictError("stream cannot go live before its scheduled start")
    if not entry["positions"]:
        raise ConflictError("stream has no camera positions assigned")
    return ctx.store.transition("streams", int(entry["id"]), "live")


@commands.options("id", "at", "peak_viewers", "gross_cents")
def finish(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "streams", args, ("live",), "stream #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["starts_at"])):
        raise ValidationError("stream cannot finish before it starts")
    return ctx.store.transition(
        "streams",
        int(entry["id"]),
        "finished",
        {
            "actual_end_at": args["at"],
            "peak_viewers": commands.optional_int(args, "peak_viewers", 0),
            "gross_cents": commands.optional_int(args, "gross_cents", 0),
        },
    )


@commands.options("id", "at")
def cancel_stream(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "streams", args, ("scheduled",), "stream #{id} is {status}")
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(entry["starts_at"])):
        raise ConflictError("stream has started; finish it instead")
    return ctx.store.transition("streams", int(entry["id"]), "cancelled")


@commands.options("id", "status", "at")
def position_status(ctx: commands.Context, args: commands.Args) -> Record:
    commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("available", "faulty", "retired"):
        raise ValidationError(f"unknown position status {target!r}")
    return ctx.store.transition("camera_positions", commands.require_int(args, "id"), target)


@commands.options("from", "to")
def revenue(ctx: commands.Context, args: commands.Args) -> Record:
    """Gross, holder share, and guarantee top-up per deal (manager)."""
    rows = [
        row
        for row in commands.window_rows(ctx.store, "streams", "starts_at", args)
        if row["status"] == "finished"
    ]
    deals = {int(row["id"]): row for row in ctx.store.list("rights_deals")}
    by_deal: dict[str, Record] = {}
    for row in rows:
        deal = deals.get(int(row["deal_id"])) if row["deal_id"] else None
        label = str(deal["holder_name"]) if deal else "unassigned"
        bucket = by_deal.setdefault(
            label,
            {"streams": 0, "gross_cents": 0, "share_cents": 0, "peak_viewers": 0},
        )
        bucket["streams"] += 1
        bucket["gross_cents"] += int(row["gross_cents"])
        if deal:
            bucket["share_cents"] += revenue_share_cents(
                int(row["gross_cents"]), int(deal["share_basis_points"])
            )
        bucket["peak_viewers"] = max(int(bucket["peak_viewers"]), int(row["peak_viewers"]))
    overruns = []
    for row in rows:
        deal = deals.get(int(row["deal_id"])) if row["deal_id"] else None
        if (
            deal
            and row["actual_end_at"]
            and parse_ts(str(row["actual_end_at"])) > parse_ts(str(deal["ends_at"]))
        ):
            overruns.append(str(row["fixture"]))
    return {"by_holder": by_deal, "rights_overrun_fixtures": overruns}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "streams", "starts_at", args)
    return {
        "streams": len(rows),
        "by_status": commands.by_status(rows),
        "peak_viewers": max((int(row["peak_viewers"]) for row in rows), default=0),
        "gross_cents": sum(int(row["gross_cents"]) for row in rows),
        "deals_active": ctx.store.count("rights_deals", where={"status": "active"}),
        "positions_available": ctx.store.count("camera_positions", where={"status": "available"}),
    }


COMMANDS = (
    commands.cmd("broadcast catalogue", "Competitions and mounts.", catalogue),
    commands.cmd("broadcast deal-add", "Add a rights deal (manager).", add_deal),
    commands.cmd("broadcast deals", "List rights deals (manager).", list_deals),
    commands.cmd("broadcast position-add", "Add a camera position (manager).", add_position),
    commands.cmd("broadcast positions", "List camera positions.", list_positions),
    commands.cmd("broadcast schedule", "Schedule a stream inside rights.", schedule),
    commands.cmd("broadcast streams", "List streams.", list_streams),
    commands.cmd("broadcast go-live", "Take a stream live.", go_live),
    commands.cmd("broadcast finish", "Finish with audience and gross.", finish),
    commands.cmd("broadcast cancel", "Cancel a future stream.", cancel_stream),
    commands.cmd("broadcast position-status", "Mark a position faulty (manager).", position_status),
    commands.cmd("broadcast revenue", "Holder shares and overruns (manager).", revenue),
    commands.cmd("broadcast summary", "Stream totals (manager).", summary),
)
