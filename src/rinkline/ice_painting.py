"""Ice painting: white base, lines, and logos sealed under clear ice.

Rules unique to this slice:
- Paint quantity is computed from sheet area and coats at an exact
  coverage rate, rounded up to whole litres; ordering less than
  the computed need for a job is refused at planning time.
- Layers go down in order only: white base, then markings, then
  logos, then clear seal. A job cannot seal before its markings
  are recorded, and each layer needs its drying interval from the
  previous layer's explicit finish time.
- Line widths are the rulebook widths in millimetres; a marking
  recorded at another width is a validation error, not a variant.
- Paint stock is exact: issuing paint to a job cannot pass stock
  on hand, and leftover returned paint goes back into stock in
  the same transaction.
- The palette and line widths are viewer-safe. Recording layers
  needs an operator; planning jobs, stock, and the cost summary
  need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

COVERAGE_M2_PER_LITRE = 8
LAYER_ORDER = ("white_base", "markings", "logos", "clear_seal")
DRYING_HOURS = {"white_base": 6, "markings": 4, "logos": 4, "clear_seal": 12}
LINE_WIDTHS_MM = {
    "goal_line": 50,
    "blue_line": 300,
    "red_line": 300,
    "faceoff_circle": 50,
    "crease": 50,
    "trapezoid": 50,
}
PAINT_COLOURS = ("white", "red", "blue", "yellow", "black", "green")


def litres_needed(area_m2: int, coats: int) -> int:
    """Whole litres for an area and coat count, always rounded up."""
    if area_m2 < 1 or coats < 1:
        raise ValidationError("area_m2 and coats must be at least 1")
    return -(-area_m2 * coats // COVERAGE_M2_PER_LITRE)


def earliest_next_layer(previous_layer: str, finished_at: str) -> str:
    """Earliest start of the next layer after its drying interval."""
    if previous_layer not in DRYING_HOURS:
        raise ValidationError(f"unknown layer {previous_layer!r}")
    return format_ts(
        parse_ts(finished_at, "finished_at") + timedelta(hours=DRYING_HOURS[previous_layer])
    )


def _validate_job(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    area = int(sheet["length_m"]) * int(sheet["width_m"])
    needed = litres_needed(area, int(values["coats"]))
    if int(values["paint_ordered_litres"]) < needed:
        raise ValidationError(f"job needs {needed} litres for {area} m2, ordered less")


def _validate_layer(store: Store, values: Record) -> None:
    job = store.get("paint_jobs", int(values["job_id"]))
    if job["status"] in ("sealed", "cancelled") and "id" not in values:
        raise ConflictError(f"paint job is {job['status']}")
    if parse_ts(str(values["finished_at"])) <= parse_ts(str(values["started_at"])):
        raise ValidationError("layer finished_at must be after started_at")


def _validate_marking(store: Store, values: Record) -> None:
    store.get("paint_jobs", int(values["job_id"]))
    expected = LINE_WIDTHS_MM[str(values["marking"])]
    if int(values["width_mm"]) != expected:
        raise ValidationError(f"{values['marking']} width must be {expected} mm")


def _validate_stock(_store: Store, values: Record) -> None:
    if int(values["litres_on_hand"]) < 0:
        raise ValidationError("litres_on_hand must not be negative")


JOB_SPEC = Spec(
    table="paint_jobs",
    fields=(
        ref("sheet_id"),
        stamp("planned_at"),
        count("coats", minimum=1, maximum=10),
        count("paint_ordered_litres", maximum=100_000),
        money("budget_cents", default=0),
        status("planned", ("planned", "painting", "sealed", "cancelled")),
    ),
    transitions={"planned": ("painting", "cancelled"), "painting": ("sealed", "cancelled")},
    validate=_validate_job,
)

LAYER_SPEC = Spec(
    table="paint_layers",
    fields=(
        ref("job_id"),
        text("layer", choices=LAYER_ORDER),
        stamp("started_at"),
        stamp("finished_at"),
        count("litres_used", maximum=100_000),
        text("applied_by", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_layer,
)

MARKING_SPEC = Spec(
    table="paint_markings",
    fields=(
        ref("job_id"),
        text("marking", choices=tuple(LINE_WIDTHS_MM)),
        text("colour", choices=PAINT_COLOURS),
        count("width_mm", minimum=1, maximum=1_000),
        count("count_painted", minimum=1, maximum=100, default=1),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_marking,
)

STOCK_SPEC = Spec(
    table="paint_stock",
    fields=(
        text("colour", choices=PAINT_COLOURS),
        count("litres_on_hand", maximum=100_000, default=0),
        money("cost_per_litre_cents", default=0),
        stamp("expires_at"),
        status("usable", ("usable", "expired", "disposed")),
    ),
    unique=("colour",),
    transitions={"usable": ("expired", "disposed"), "expired": ("disposed",)},
    validate=_validate_stock,
)

SPECS = {s.table: s for s in (JOB_SPEC, LAYER_SPEC, MARKING_SPEC, STOCK_SPEC)}

catalogue = commands.catalogue_of(
    colours=PAINT_COLOURS,
    layers=LAYER_ORDER,
    line_widths_mm=dict(LINE_WIDTHS_MM),
    coverage_m2_per_litre=COVERAGE_M2_PER_LITRE,
)
add_job = commands.creator(
    "paint_jobs", ("sheet_id", "planned_at", "coats", "paint_ordered_litres", "budget_cents")
)
list_jobs = commands.lister("paint_jobs", order="planned_at", filters=("status",))
add_stock = commands.creator(
    "paint_stock", ("colour", "litres_on_hand", "cost_per_litre_cents", "expires_at")
)
list_stock = commands.lister("paint_stock", order="colour", filters=("status",))
add_marking = commands.creator(
    "paint_markings", ("job_id", "marking", "colour", "width_mm", "count_painted")
)


@commands.options("job_id", "layer", "started_at", "finished_at", "litres_used", "colour")
def record_layer(ctx: commands.Context, args: commands.Args) -> Record:
    """Record one layer, enforcing order, drying, and paint stock."""
    job = ctx.store.get("paint_jobs", commands.require_int(args, "job_id"))
    layer = commands.require(args, "layer")
    if layer not in LAYER_ORDER:
        raise ValidationError(f"unknown layer {layer!r}")
    commands.require_date(args, "started_at")
    commands.require_date(args, "finished_at")
    done = [
        row
        for row in ctx.store.list("paint_layers", where={"job_id": job["id"]})
        if row["status"] == "recorded"
    ]
    expected_index = len(done)
    if expected_index >= len(LAYER_ORDER) or LAYER_ORDER[expected_index] != layer:
        wanted = LAYER_ORDER[expected_index] if expected_index < len(LAYER_ORDER) else "none"
        raise ConflictError(f"next layer must be {wanted}, not {layer}")
    if done:
        earliest = earliest_next_layer(str(done[-1]["layer"]), str(done[-1]["finished_at"]))
        if parse_ts(args["started_at"], "started_at") < parse_ts(earliest):
            raise ConflictError(f"layer cannot start before {earliest} (drying)")
    if layer == "clear_seal":
        markings = ctx.store.list("paint_markings", where={"job_id": job["id"]})
        if not markings:
            raise ConflictError("cannot seal before markings are recorded")
    litres = commands.require_int(args, "litres_used")
    colour = commands.require(args, "colour")
    with ctx.store.transaction():
        stock = ctx.store.find("paint_stock", colour=colour)
        if stock is None or stock["status"] != "usable":
            raise ConflictError(f"no usable {colour} paint in stock")
        if litres > int(stock["litres_on_hand"]):
            raise ValidationError(f"only {stock['litres_on_hand']} litres of {colour} on hand")
        entry = ctx.store.create(
            "paint_layers",
            {
                "job_id": job["id"],
                "layer": layer,
                "started_at": args["started_at"],
                "finished_at": args["finished_at"],
                "litres_used": litres,
                "applied_by": ctx.actor.name,
            },
        )
        ctx.store.update(
            "paint_stock",
            int(stock["id"]),
            {"litres_on_hand": int(stock["litres_on_hand"]) - litres},
        )
        target = "sealed" if layer == "clear_seal" else "painting"
        if job["status"] != target:
            ctx.store.transition("paint_jobs", int(job["id"]), target)
    entry["job_status"] = target
    return entry


@commands.options("colour", "litres", "at")
def return_paint(ctx: commands.Context, args: commands.Args) -> Record:
    """Return leftover paint to stock, exact litres."""
    commands.require_date(args, "at")
    litres = commands.require_int(args, "litres")
    if litres < 1:
        raise ValidationError("litres must be at least 1")
    stock = ctx.store.find("paint_stock", colour=commands.require(args, "colour"))
    if stock is None:
        raise ConflictError("no stock row for that colour")
    return ctx.store.update(
        "paint_stock",
        int(stock["id"]),
        {"litres_on_hand": int(stock["litres_on_hand"]) + litres},
    )


@commands.options("sheet_id", "coats")
def quote(ctx: commands.Context, args: commands.Args) -> Record:
    """Litres and paint cost for a sheet at a coat count."""
    sheet = ctx.store.get("ice_sheets", commands.require_int(args, "sheet_id"))
    area = int(sheet["length_m"]) * int(sheet["width_m"])
    coats = commands.require_int(args, "coats")
    litres = litres_needed(area, coats)
    white = ctx.store.find("paint_stock", colour="white")
    per_litre = int(white["cost_per_litre_cents"]) if white else 0
    return {
        "sheet": sheet["name"],
        "area_m2": area,
        "coats": coats,
        "litres_needed": litres,
        "paint_cost_cents": litres * per_litre,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Paint used and stock value over a window (manager)."""
    layers = commands.window_rows(ctx.store, "paint_layers", "started_at", args, status="recorded")
    stock = ctx.store.list("paint_stock", where={"status": "usable"})
    jobs = ctx.store.list("paint_jobs")
    return {
        "jobs": len(jobs),
        "sealed_jobs": commands.count_where(jobs, "status", "sealed"),
        "layers": len(layers),
        "litres_used": commands.total_cents(layers, "litres_used"),
        "stock_litres": commands.total_cents(stock, "litres_on_hand"),
        "stock_value_cents": sum(
            int(r["litres_on_hand"]) * int(r["cost_per_litre_cents"]) for r in stock
        ),
        "budget_cents": commands.total_cents(jobs, "budget_cents"),
    }


COMMANDS = (
    commands.cmd("ice-paint catalogue", "Palette, layers, line widths.", catalogue),
    commands.cmd("ice-paint jobs", "List paint jobs.", list_jobs),
    commands.cmd("ice-paint quote", "Litres needed for a sheet.", quote),
    commands.cmd("ice-paint job-add", "Plan a paint job (manager).", add_job),
    commands.cmd("ice-paint layer", "Record one paint layer.", record_layer),
    commands.cmd("ice-paint marking", "Record a painted marking.", add_marking),
    commands.cmd("ice-paint return", "Return leftover paint.", return_paint),
    commands.cmd("ice-paint stock", "Paint stock (manager).", list_stock),
    commands.cmd("ice-paint stock-add", "Add paint stock (manager).", add_stock),
    commands.cmd("ice-paint summary", "Paint usage summary (manager).", summary),
)
