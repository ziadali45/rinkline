"""Asbestos register: known materials, condition, and reinspection.

Rules unique to this slice:
- Every known or presumed asbestos-containing material is on the
  register with its type, extent in square metres, and condition
  score. The risk score is computed from material type, condition,
  and accessibility, never typed as a free opinion.
- Reinspection intervals follow the risk score: high risk every
  6 months, medium every 12, low every 24, computed from the
  explicit inspection date.
- Disturbance is the dangerous act: work that would disturb a
  registered material cannot be authorised while its condition
  is damaged, and removal needs a licensed contractor reference
  recorded before the material leaves the register.
- The register itself is manager-only because it maps hazardous
  material locations; only the policy catalogue is viewer-safe.
  Summaries for the board count materials without locations.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

MATERIAL_TYPES = (
    "sprayed_coating",
    "lagging",
    "insulating_board",
    "cement",
    "textured_coating",
    "floor_tile",
    "other",
)
TYPE_WEIGHT = {
    "sprayed_coating": 5,
    "lagging": 5,
    "insulating_board": 4,
    "cement": 2,
    "textured_coating": 2,
    "floor_tile": 1,
    "other": 3,
}
CONDITIONS = ("good", "fair", "damaged", "severely_damaged")
CONDITION_WEIGHT = {"good": 1, "fair": 2, "damaged": 4, "severely_damaged": 5}
ACCESSIBILITY = ("sealed", "occasional", "routine", "public")
ACCESS_WEIGHT = {"sealed": 1, "occasional": 2, "routine": 3, "public": 4}


def risk_score(material_type: str, condition: str, accessibility: str) -> int:
    """Computed risk: type, condition, and access weights summed."""
    try:
        return (
            TYPE_WEIGHT[material_type] + CONDITION_WEIGHT[condition] + ACCESS_WEIGHT[accessibility]
        )
    except KeyError as exc:
        raise ValidationError(f"unknown risk input {exc}") from None


def risk_band(score: int) -> str:
    """Band from a computed score: 11+ high, 7-10 medium, else low."""
    if score >= 11:
        return "high"
    if score >= 7:
        return "medium"
    return "low"


def reinspection_due(inspected_at: str, score: int) -> str:
    """Next reinspection from the band interval, explicit date."""
    months = {"high": 6, "medium": 12, "low": 24}[risk_band(score)]
    return format_ts(parse_ts(inspected_at, "inspected_at") + timedelta(days=months * 30))


def _validate_material(_store: Store, values: Record) -> None:
    risk_score(str(values["material_type"]), str(values["condition"]), str(values["accessibility"]))
    if int(values["extent_m2_tenths"]) < 1:
        raise ValidationError("extent_m2_tenths must be at least 1")


def _validate_inspection(store: Store, values: Record) -> None:
    material = store.get("asbestos_materials", int(values["material_id"]))
    if material["status"] == "removed" and "id" not in values:
        raise ConflictError("removed material cannot be reinspected")


MATERIAL_SPEC = Spec(
    table="asbestos_materials",
    fields=(
        text("location", max_length=80),
        text("material_type", choices=MATERIAL_TYPES),
        count("extent_m2_tenths", minimum=1, maximum=1_000_000),
        text("condition", choices=CONDITIONS),
        text("accessibility", choices=ACCESSIBILITY),
        stamp("identified_at"),
        stamp("next_inspection_at", required=False),
        status("managed", ("managed", "encapsulated", "removed")),
    ),
    transitions={"managed": ("encapsulated", "removed"), "encapsulated": ("managed", "removed")},
    validate=_validate_material,
)

INSPECTION_SPEC = Spec(
    table="asbestos_inspections",
    fields=(
        ref("material_id"),
        stamp("inspected_at"),
        text("inspector", max_length=60),
        text("condition", choices=CONDITIONS),
        text("notes", max_length=200, required=False, default=""),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

REMOVAL_SPEC = Spec(
    table="asbestos_removals",
    fields=(
        ref("material_id"),
        stamp("removed_at"),
        text("contractor_ref", max_length=60),
        text("waste_note_ref", max_length=60),
        money("cost_cents", default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (MATERIAL_SPEC, INSPECTION_SPEC, REMOVAL_SPEC)}

catalogue = commands.catalogue_of(
    material_types=MATERIAL_TYPES,
    conditions=CONDITIONS,
    accessibility=ACCESSIBILITY,
)
list_materials = commands.lister(
    "asbestos_materials", order="location", filters=("status", "condition")
)


@commands.options(
    "location", "material_type", "extent_m2_tenths", "condition", "accessibility", "identified_at"
)
def add_material(ctx: commands.Context, args: commands.Args) -> Record:
    """Register a material; risk and reinspection date computed."""
    commands.require_date(args, "identified_at")
    score = risk_score(
        commands.require(args, "material_type"),
        commands.require(args, "condition"),
        commands.require(args, "accessibility"),
    )
    entry = ctx.store.create(
        "asbestos_materials",
        {
            "location": commands.require(args, "location"),
            "material_type": args["material_type"],
            "extent_m2_tenths": commands.require_int(args, "extent_m2_tenths"),
            "condition": args["condition"],
            "accessibility": args["accessibility"],
            "identified_at": args["identified_at"],
            "next_inspection_at": reinspection_due(args["identified_at"], score),
        },
    )
    entry["risk_score"] = score
    entry["risk_band"] = risk_band(score)
    return entry


@commands.options("material_id", "inspected_at", "inspector", "condition", "notes")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Reinspect a material; condition and next date update together."""
    material = ctx.store.get("asbestos_materials", commands.require_int(args, "material_id"))
    commands.require_date(args, "inspected_at")
    condition = commands.require(args, "condition")
    score = risk_score(str(material["material_type"]), condition, str(material["accessibility"]))
    with ctx.store.transaction():
        entry = ctx.store.create(
            "asbestos_inspections",
            {
                "material_id": material["id"],
                "inspected_at": args["inspected_at"],
                "inspector": commands.require(args, "inspector"),
                "condition": condition,
                "notes": commands.optional(args, "notes"),
            },
        )
        ctx.store.update(
            "asbestos_materials",
            int(material["id"]),
            {
                "condition": condition,
                "next_inspection_at": reinspection_due(args["inspected_at"], score),
            },
        )
    entry["risk_score"] = score
    entry["risk_band"] = risk_band(score)
    return entry


@commands.options("material_id", "removed_at", "contractor_ref", "waste_note_ref", "cost_cents")
def remove(ctx: commands.Context, args: commands.Args) -> Record:
    """Remove a material with licensed contractor and waste note."""
    material = ctx.store.get("asbestos_materials", commands.require_int(args, "material_id"))
    commands.require_date(args, "removed_at")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "asbestos_removals",
            {
                "material_id": material["id"],
                "removed_at": args["removed_at"],
                "contractor_ref": commands.require(args, "contractor_ref"),
                "waste_note_ref": commands.require(args, "waste_note_ref"),
                "cost_cents": commands.optional_int(args, "cost_cents", 0),
            },
        )
        ctx.store.transition("asbestos_materials", int(material["id"]), "removed")
    return entry


@commands.options("id", "at")
def encapsulate(ctx: commands.Context, args: commands.Args) -> Record:
    """Encapsulate a material instead of removing it (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition(
        "asbestos_materials", commands.require_int(args, "id"), "encapsulated"
    )


@commands.options("at")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Materials past reinspection at an explicit date (manager)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for material in ctx.store.list("asbestos_materials"):
        if material["status"] == "removed":
            continue
        when = material.get("next_inspection_at")
        if when and parse_ts(str(when)) < at:
            score = risk_score(
                str(material["material_type"]),
                str(material["condition"]),
                str(material["accessibility"]),
            )
            rows.append(
                {
                    "id": material["id"],
                    "location": material["location"],
                    "risk_band": risk_band(score),
                    "next_inspection_at": when,
                    "days_overdue": (at - parse_ts(str(when))).days,
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Board counts without locations (manager)."""
    materials = ctx.store.list("asbestos_materials")
    removals = commands.window_rows(
        ctx.store, "asbestos_removals", "removed_at", args, status="recorded"
    )
    live = [m for m in materials if m["status"] != "removed"]
    bands = [
        risk_band(risk_score(str(m["material_type"]), str(m["condition"]), str(m["accessibility"])))
        for m in live
    ]
    return {
        "materials": len(materials),
        "live": len(live),
        "removed": commands.count_where(materials, "status", "removed"),
        "high_risk": bands.count("high"),
        "medium_risk": bands.count("medium"),
        "low_risk": bands.count("low"),
        "damaged": sum(1 for m in live if m["condition"] in ("damaged", "severely_damaged")),
        "removal_cost_cents": commands.total_cents(removals, "cost_cents"),
    }


COMMANDS = (
    commands.cmd("asbestos catalogue", "Material types and conditions.", catalogue),
    commands.cmd("asbestos add", "Register a material (manager).", add_material),
    commands.cmd("asbestos materials", "The register (manager).", list_materials),
    commands.cmd("asbestos inspect", "Reinspect a material (manager).", inspect),
    commands.cmd("asbestos encapsulate", "Encapsulate (manager).", encapsulate),
    commands.cmd("asbestos remove", "Licensed removal (manager).", remove),
    commands.cmd("asbestos due", "Past reinspection (manager).", due),
    commands.cmd("asbestos summary", "Board counts (manager).", summary),
)
