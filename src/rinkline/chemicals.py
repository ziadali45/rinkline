"""Chemical store (COSHH): segregation, stock, and spills.

Rules unique to this slice:
- Incompatible hazard classes cannot share a storage zone: acids
  never sit with alkalis, oxidisers never with flammables. The
  segregation matrix is stated once here and enforced on every
  stock placement, not left to a poster on the wall.
- Stock is exact litres tenths. Issuing chemical to a job cannot
  pass stock on hand, expired stock cannot be issued at all, and
  a spill writes off exactly the spilled quantity with a report.
- Every chemical carries its safety data sheet reference and
  review date; a chemical whose sheet review is overdue at an
  explicit date is listed and cannot be issued until reviewed.
- Concentrations matter: dilution is computed from stock
  concentration to working concentration in exact tenths, and a
  dilution that would need more stock than the batch is refused.
- Hazard classes are viewer-safe. Issuing needs an operator;
  stock, zones, spill closure, and the summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

HAZARD_CLASSES = (
    "acid",
    "alkali",
    "oxidiser",
    "flammable",
    "toxic",
    "corrosive",
    "environmental",
    "general",
)
INCOMPATIBLE = {
    "acid": ("alkali", "oxidiser"),
    "alkali": ("acid",),
    "oxidiser": ("flammable", "acid"),
    "flammable": ("oxidiser",),
    "toxic": (),
    "corrosive": ("flammable",),
    "environmental": (),
    "general": (),
}


def compatible(first: str, second: str) -> bool:
    """True when two hazard classes may share a storage zone."""
    if first not in INCOMPATIBLE or second not in INCOMPATIBLE:
        raise ValidationError(f"unknown hazard class {first!r} or {second!r}")
    return second not in INCOMPATIBLE[first] and first not in INCOMPATIBLE[second]


def stock_for_dilution(
    batch_litres_tenths: int, stock_pct_tenths: int, working_pct_tenths: int
) -> int:
    """Stock tenths needed to make a batch at working concentration."""
    if working_pct_tenths < 1 or stock_pct_tenths <= working_pct_tenths:
        raise ValidationError("stock must be stronger than the working concentration")
    needed = -(-batch_litres_tenths * working_pct_tenths // stock_pct_tenths)
    if needed > batch_litres_tenths:
        raise ValidationError("dilution needs more stock than the batch size")
    return needed


def _validate_chemical(store: Store, values: Record) -> None:
    zone = str(values["zone"])
    for other in store.list("chemical_stock", where={"zone": zone}):
        if other["id"] == values.get("id") or other["status"] != "stored":
            continue
        if not compatible(str(values["hazard_class"]), str(other["hazard_class"])):
            raise ConflictError(
                f"{values['hazard_class']} cannot share zone {zone} "
                f"with {other['hazard_class']} ({other['name']})"
            )
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["received_at"])):
        raise ValidationError("chemical expires_at must be after received_at")


def _validate_issue(store: Store, values: Record) -> None:
    chemical = store.get("chemical_stock", int(values["chemical_id"]))
    if chemical["status"] != "stored" and "id" not in values:
        raise ConflictError(f"chemical {chemical['name']} is {chemical['status']}")
    if parse_ts(str(values["issued_at"])) >= parse_ts(str(chemical["expires_at"])):
        raise ValidationError("expired chemical cannot be issued")
    if parse_ts(str(values["issued_at"])) > parse_ts(str(chemical["sds_review_at"])):
        raise ValidationError("safety data sheet review is overdue; cannot issue")


CHEMICAL_SPEC = Spec(
    table="chemical_stock",
    fields=(
        text("name", max_length=80),
        text("hazard_class", choices=HAZARD_CLASSES),
        text("zone", max_length=30),
        count("litres_tenths", maximum=1_000_000, default=0),
        count("concentration_pct_tenths", minimum=1, maximum=1000),
        text("sds_ref", max_length=60),
        stamp("sds_review_at"),
        stamp("received_at"),
        stamp("expires_at"),
        status("stored", ("stored", "quarantined", "disposed")),
    ),
    transitions={"stored": ("quarantined", "disposed"), "quarantined": ("stored", "disposed")},
    validate=_validate_chemical,
)

ISSUE_SPEC = Spec(
    table="chemical_issues",
    fields=(
        ref("chemical_id"),
        stamp("issued_at"),
        text("issued_to", max_length=60),
        text("purpose", max_length=80),
        count("litres_tenths", minimum=1, maximum=1_000_000),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_issue,
)

SPILL_SPEC = Spec(
    table="chemical_spills",
    fields=(
        ref("chemical_id"),
        stamp("spilled_at"),
        count("litres_tenths", minimum=1, maximum=1_000_000),
        text("reported_by", max_length=60),
        text("cleanup", max_length=200, required=False, default=""),
        stamp("closed_at", required=False),
        status("open", ("open", "closed")),
    ),
    transitions={"open": ("closed",)},
)

SPECS = {s.table: s for s in (CHEMICAL_SPEC, ISSUE_SPEC, SPILL_SPEC)}

catalogue = commands.catalogue_of(
    hazard_classes=HAZARD_CLASSES,
    incompatible={name: list(others) for name, others in INCOMPATIBLE.items()},
)
add_chemical = commands.creator(
    "chemical_stock",
    (
        "name",
        "hazard_class",
        "zone",
        "litres_tenths",
        "concentration_pct_tenths",
        "sds_ref",
        "sds_review_at",
        "received_at",
        "expires_at",
    ),
)
list_stock = commands.lister(
    "chemical_stock", order="name", filters=("zone", "hazard_class", "status")
)


@commands.options("chemical_id", "issued_at", "issued_to", "purpose", "litres_tenths")
def issue(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue chemical to a job; stock and sheet review are exact."""
    chemical = ctx.store.get("chemical_stock", commands.require_int(args, "chemical_id"))
    commands.require_date(args, "issued_at")
    litres = commands.require_int(args, "litres_tenths")
    if litres > int(chemical["litres_tenths"]):
        raise ValidationError(f"only {chemical['litres_tenths']} tenths of a litre on hand")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "chemical_issues",
            {
                "chemical_id": chemical["id"],
                "issued_at": args["issued_at"],
                "issued_to": commands.require(args, "issued_to"),
                "purpose": commands.require(args, "purpose"),
                "litres_tenths": litres,
            },
        )
        ctx.store.update(
            "chemical_stock",
            int(chemical["id"]),
            {"litres_tenths": int(chemical["litres_tenths"]) - litres},
        )
    entry["remaining_tenths"] = int(chemical["litres_tenths"]) - litres
    return entry


@commands.options("chemical_id", "spilled_at", "litres_tenths")
def spill(ctx: commands.Context, args: commands.Args) -> Record:
    """Report a spill; stock writes off exactly what was spilled."""
    chemical = ctx.store.get("chemical_stock", commands.require_int(args, "chemical_id"))
    commands.require_date(args, "spilled_at")
    litres = commands.require_int(args, "litres_tenths")
    if litres > int(chemical["litres_tenths"]):
        raise ValidationError("spill cannot exceed stock on hand")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "chemical_spills",
            {
                "chemical_id": chemical["id"],
                "spilled_at": args["spilled_at"],
                "litres_tenths": litres,
                "reported_by": ctx.actor.name,
            },
        )
        ctx.store.update(
            "chemical_stock",
            int(chemical["id"]),
            {"litres_tenths": int(chemical["litres_tenths"]) - litres},
        )
    return entry


@commands.options("id", "closed_at", "cleanup")
def close_spill(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a spill with its cleanup record (manager)."""
    commands.require_date(args, "closed_at")
    return ctx.store.transition(
        "chemical_spills",
        commands.require_int(args, "id"),
        "closed",
        {"closed_at": args["closed_at"], "cleanup": commands.require(args, "cleanup")},
    )


@commands.options("chemical_id", "batch_litres_tenths", "working_pct_tenths")
def dilute(ctx: commands.Context, args: commands.Args) -> Record:
    """Stock needed to dilute a batch to working concentration."""
    chemical = ctx.store.get("chemical_stock", commands.require_int(args, "chemical_id"))
    batch = commands.require_int(args, "batch_litres_tenths")
    working = commands.require_int(args, "working_pct_tenths")
    needed = stock_for_dilution(batch, int(chemical["concentration_pct_tenths"]), working)
    return {
        "chemical": chemical["name"],
        "batch_litres_tenths": batch,
        "stock_needed_tenths": needed,
        "water_tenths": batch - needed,
        "enough_stock": needed <= int(chemical["litres_tenths"]),
    }


@commands.options("at")
def reviews_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Chemicals whose safety sheet review is overdue (manager)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for chemical in ctx.store.list("chemical_stock", where={"status": "stored"}):
        if parse_ts(str(chemical["sds_review_at"])) < at:
            rows.append(
                {
                    "name": chemical["name"],
                    "zone": chemical["zone"],
                    "sds_ref": chemical["sds_ref"],
                    "sds_review_at": chemical["sds_review_at"],
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Issues, spills, and stock by hazard class (manager)."""
    issues = commands.window_rows(
        ctx.store, "chemical_issues", "issued_at", args, status="recorded"
    )
    spills = ctx.store.list("chemical_spills")
    stock = ctx.store.list("chemical_stock", where={"status": "stored"})
    return {
        "chemicals_stored": len(stock),
        "stock_litres_tenths": commands.total_cents(stock, "litres_tenths"),
        "issues": len(issues),
        "issued_litres_tenths": commands.total_cents(issues, "litres_tenths"),
        "open_spills": commands.count_where(spills, "status", "open"),
        "spilled_litres_tenths": commands.total_cents(spills, "litres_tenths"),
        "by_hazard_class": {
            name: commands.count_where(stock, "hazard_class", name) for name in HAZARD_CLASSES
        },
    }


COMMANDS = (
    commands.cmd("chemicals catalogue", "Hazard classes and segregation.", catalogue),
    commands.cmd("chemicals add", "Add chemical stock (manager).", add_chemical),
    commands.cmd("chemicals stock", "Chemical stock (manager).", list_stock),
    commands.cmd("chemicals issue", "Issue chemical to a job.", issue),
    commands.cmd("chemicals spill", "Report a spill.", spill),
    commands.cmd("chemicals dilute", "Dilution calculation.", dilute),
    commands.cmd("chemicals close-spill", "Close a spill (manager).", close_spill),
    commands.cmd("chemicals reviews-due", "Overdue sheet reviews (manager).", reviews_due),
    commands.cmd("chemicals summary", "Chemical summary (manager).", summary),
)
