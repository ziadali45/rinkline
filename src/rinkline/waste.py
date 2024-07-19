"""Waste streams and collections: diversion without greenwash.

Rules unique to this slice:
- Weights are whole kilograms and contamination is whole percent,
  so the diversion rate is exact integer arithmetic: recycled and
  composted kilograms over all collected kilograms, in basis
  points, never a float someone can round in their favour.
- A load contaminated past its stream limit is rejected, not
  collected: it records as rejected with the measured percent, so
  the summary shows both what left the building and what the
  contractor refused to take.
- Containers have a capacity in kilograms; a collection heavier
  than the container is a data error, not a heroic lift, and a
  stream with no collection inside its interval is overdue.
- Hazardous streams (oils, chemicals, batteries) need a licensed
  contractor name and a consignment note reference on every
  collection; general waste needs neither.
- Stream definitions and diversion are viewer-safe. Recording a
  collection needs an operator; adding streams and the contractor
  report need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

STREAMS = ("general", "recycling", "food", "glass", "cardboard", "hazardous")
DIVERTED = ("recycling", "food", "glass", "cardboard")
CONTAMINATION_LIMIT_PCT = {
    "general": 100,
    "recycling": 10,
    "food": 5,
    "glass": 5,
    "cardboard": 10,
    "hazardous": 0,
}


def diversion_basis_points(diverted_kg: int, total_kg: int) -> int:
    """Exact diversion rate in basis points (10000 = 100%)."""
    if total_kg <= 0:
        return 0
    if diverted_kg < 0 or diverted_kg > total_kg:
        raise ValidationError("diverted kilograms must sit inside the total")
    return diverted_kg * 10_000 // total_kg


def _validate_stream(_store: Store, values: Record) -> None:
    if int(values["collection_interval_days"]) < 1:
        raise ValidationError("collection interval must be at least one day")


def _validate_collection(store: Store, values: Record) -> None:
    stream = store.get("waste_streams", int(values["stream_id"]))
    if values["status"] in ("collected", "rejected") and stream["status"] != "active":
        raise ConflictError(f"stream {stream['name']} is {stream['status']}")
    if int(values["weight_kg"]) > int(stream["container_capacity_kg"]):
        raise ValidationError(
            f"{values['weight_kg']} kg exceeds the {stream['container_capacity_kg']} kg container"
        )
    if str(stream["kind"]) == "hazardous":
        if not str(values.get("consignment_note") or "").strip():
            raise ValidationError("hazardous collections need a consignment_note")
        if not str(values.get("contractor_name") or "").strip():
            raise ValidationError("hazardous collections need a contractor_name")


def _classify_collection(store: Store, values: Record) -> None:
    _validate_collection(store, values)
    stream = store.get("waste_streams", int(values["stream_id"]))
    limit = CONTAMINATION_LIMIT_PCT[str(stream["kind"])]
    if int(values["contamination_pct"]) > limit:
        values["status"] = "rejected"


STREAM_SPEC = Spec(
    table="waste_streams",
    fields=(
        text("name", max_length=60),
        text("kind", choices=STREAMS),
        count("container_capacity_kg", minimum=1, maximum=100_000),
        count("collection_interval_days", minimum=1, maximum=90),
        text("compound_zone", max_length=40),
        status("active", ("active", "paused", "retired")),
    ),
    unique=("name",),
    transitions={"active": ("paused", "retired"), "paused": ("active", "retired")},
    validate=_validate_stream,
)

COLLECTION_SPEC = Spec(
    table="waste_collections",
    fields=(
        ref("stream_id"),
        stamp("collected_at"),
        count("weight_kg", minimum=1, maximum=100_000),
        count("contamination_pct", maximum=100, default=0),
        text("contractor_name", max_length=80, required=False),
        text("consignment_note", max_length=40, required=False),
        count("cost_cents", maximum=10_000_000, default=0),
        status("collected", ("collected", "rejected", "void")),
    ),
    transitions={"collected": ("void",), "rejected": ("void",)},
    before_create=_classify_collection,
    before_update=_validate_collection,
)

SPECS = {spec.table: spec for spec in (STREAM_SPEC, COLLECTION_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Streams and contamination limits; viewer-safe."""
    return {
        "streams": list(STREAMS),
        "diverted_streams": list(DIVERTED),
        "contamination_limit_pct": dict(CONTAMINATION_LIMIT_PCT),
    }


add_stream = commands.creator(
    "waste_streams",
    ("name", "kind", "container_capacity_kg", "collection_interval_days", "compound_zone"),
)
list_streams = commands.lister("waste_streams", order="name", filters=("kind", "status"))
list_collections = commands.lister("waste_collections", order="collected_at", filters=("status",))


@commands.options(
    "stream_id",
    "collected_at",
    "weight_kg",
    "contamination_pct",
    "contractor_name",
    "consignment_note",
    "cost_cents",
)
def collect(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "stream_id": commands.require_int(args, "stream_id"),
        "collected_at": commands.require(args, "collected_at"),
        "weight_kg": commands.require_int(args, "weight_kg"),
        "contamination_pct": commands.optional_int(args, "contamination_pct", 0),
        "cost_cents": commands.optional_int(args, "cost_cents", 0),
    }
    for key in ("contractor_name", "consignment_note"):
        if args.get(key):
            values[key] = args[key]
    if int(values["cost_cents"]) < 0:
        raise ValidationError("cost_cents must not be negative")
    return ctx.store.create("waste_collections", values)


@commands.options("id", "at")
def void_collection(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx,
        "waste_collections",
        args,
        ("collected", "rejected"),
        "collection #{id} is {status}",
    )
    commands.require_date(args, "at")
    return ctx.store.transition("waste_collections", int(entry["id"]), "void")


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Active streams past their collection interval at an instant."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for stream in ctx.store.list("waste_streams", where={"status": "active"}, order="name"):
        taken = [
            row
            for row in ctx.store.list(
                "waste_collections", where={"stream_id": stream["id"]}, order="collected_at"
            )
            if row["status"] == "collected"
        ]
        last = parse_ts(str(taken[-1]["collected_at"])) if taken else None
        due = last + timedelta(days=int(stream["collection_interval_days"])) if last else None
        if due is None or at > due:
            rows.append(
                {
                    "name": stream["name"],
                    "kind": stream["kind"],
                    "last_collected_at": taken[-1]["collected_at"] if taken else None,
                    "days_overdue": (at - due).days if due else None,
                }
            )
    return rows


@commands.options("id", "status", "at")
def stream_status(ctx: commands.Context, args: commands.Args) -> Record:
    commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("active", "paused", "retired"):
        raise ValidationError(f"unknown stream status {target!r}")
    return ctx.store.transition("waste_streams", commands.require_int(args, "id"), target)


@commands.options("from", "to")
def diversion(ctx: commands.Context, args: commands.Args) -> Record:
    """Diversion rate over a window; viewer-safe aggregates."""
    rows = [
        row
        for row in commands.window_rows(ctx.store, "waste_collections", "collected_at", args)
        if row["status"] == "collected"
    ]
    kinds = {int(row["id"]): str(row["kind"]) for row in ctx.store.list("waste_streams")}
    total = sum(int(row["weight_kg"]) for row in rows)
    diverted = sum(
        int(row["weight_kg"]) for row in rows if kinds[int(row["stream_id"])] in DIVERTED
    )
    return {
        "collected_kg": total,
        "diverted_kg": diverted,
        "diversion_basis_points": diversion_basis_points(diverted, total),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "waste_collections", "collected_at", args)
    streams = {int(row["id"]): row for row in ctx.store.list("waste_streams")}
    by_kind: dict[str, Record] = {}
    for row in rows:
        if row["status"] == "void":
            continue
        kind = str(streams[int(row["stream_id"])]["kind"])
        bucket = by_kind.setdefault(
            kind, {"collections": 0, "rejected": 0, "weight_kg": 0, "cost_cents": 0}
        )
        bucket["collections"] += 1
        bucket["rejected"] += 1 if row["status"] == "rejected" else 0
        bucket["weight_kg"] += int(row["weight_kg"]) if row["status"] == "collected" else 0
        bucket["cost_cents"] += int(row["cost_cents"])
    return {
        "collections": len([row for row in rows if row["status"] != "void"]),
        "by_kind": by_kind,
        "rejected": sum(1 for row in rows if row["status"] == "rejected"),
        "total_cost_cents": sum(int(row["cost_cents"]) for row in rows),
    }


COMMANDS = (
    commands.cmd("waste catalogue", "Streams and contamination limits.", catalogue),
    commands.cmd("waste stream-add", "Add a waste stream (manager).", add_stream),
    commands.cmd("waste streams", "List waste streams.", list_streams),
    commands.cmd("waste collect", "Record a collection or rejection.", collect),
    commands.cmd("waste collections", "List collections (manager).", list_collections),
    commands.cmd("waste void", "Void a collection record (manager).", void_collection),
    commands.cmd("waste overdue", "Streams past their interval.", overdue),
    commands.cmd("waste stream-status", "Pause or retire a stream (manager).", stream_status),
    commands.cmd("waste diversion", "Diversion rate over a window.", diversion),
    commands.cmd("waste summary", "Collections by stream kind (manager).", summary),
)
