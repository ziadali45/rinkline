"""Signage: wayfinding, safety signs, and legibility.

Rules unique to this slice:
- A sign is legible only if its letter height suits its viewing
  distance: at least 1 mm of cap height per 4 metres is the
  house rule, computed exactly. A sign recorded under that ratio
  is flagged illegible at audit, not passed on opinion.
- Safety signs carry inspection intervals by kind: fire exit and
  first aid monthly, general wayfinding yearly. Overdue signs
  are listed against an explicit date.
- A damaged safety sign is a defect with a remedy clock; a
  missing fire exit sign is critical and its clock is days, not
  weeks.
- Replacement cost is quoted from sign area and material rate in
  exact cents, so the sign budget is arithmetic.
- Sign locations are viewer-safe. Inspections need an operator;
  the register, defects, and summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

SIGN_KINDS = (
    "fire_exit",
    "first_aid",
    "wayfinding",
    "rules",
    "price",
    "accessibility",
    "hazard",
    "other",
)
INSPECT_DAYS = {"fire_exit": 30, "first_aid": 30, "hazard": 90}
DEFAULT_INSPECT_DAYS = 365
MATERIAL_RATES_CENTS_M2 = {
    "aluminium": 18_000,
    "acrylic": 12_000,
    "vinyl": 4_500,
    "foam_board": 3_000,
}
MM_PER_METRE = 4  # cap height rule: 1 mm per 4 m viewing distance


def required_cap_height_mm(viewing_distance_m: int) -> int:
    """Minimum cap height for a viewing distance, house rule."""
    if viewing_distance_m < 1:
        raise ValidationError("viewing_distance_m must be at least 1")
    return -(-viewing_distance_m // MM_PER_METRE)


def is_legible(cap_height_mm: int, viewing_distance_m: int) -> bool:
    """True when cap height meets the distance rule."""
    return cap_height_mm >= required_cap_height_mm(viewing_distance_m)


def replacement_cents(area_m2_tenths: int, material: str) -> int:
    """Replacement quote from area tenths and material rate."""
    if material not in MATERIAL_RATES_CENTS_M2:
        raise ValidationError(f"unknown material {material!r}")
    return -(-area_m2_tenths * MATERIAL_RATES_CENTS_M2[material] // 10)


def _validate_sign(_store: Store, values: Record) -> None:
    if int(values["cap_height_mm"]) < 1:
        raise ValidationError("cap_height_mm must be at least 1")


SIGN_SPEC = Spec(
    table="signs",
    fields=(
        text("code", max_length=20),
        text("kind", choices=SIGN_KINDS),
        text("location", max_length=80),
        text("material", choices=tuple(MATERIAL_RATES_CENTS_M2)),
        count("cap_height_mm", minimum=1, maximum=1_000),
        count("viewing_distance_m", minimum=1, maximum=500),
        count("area_m2_tenths", minimum=1, maximum=10_000),
        stamp("last_inspected_at", required=False),
        status("in_place", ("in_place", "damaged", "missing", "removed")),
    ),
    unique=("code",),
    transitions={
        "in_place": ("damaged", "missing", "removed"),
        "damaged": ("in_place", "missing", "removed"),
        "missing": ("in_place", "removed"),
    },
    validate=_validate_sign,
)

INSPECTION_SPEC = Spec(
    table="sign_inspections",
    fields=(
        ref("sign_id"),
        stamp("inspected_at"),
        text("inspector", max_length=60),
        text("condition", choices=("good", "faded", "damaged", "missing")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (SIGN_SPEC, INSPECTION_SPEC)}

catalogue = commands.catalogue_of(
    kinds=SIGN_KINDS,
    materials=sorted(MATERIAL_RATES_CENTS_M2),
    mm_per_metre=MM_PER_METRE,
)
add_sign = commands.creator(
    "signs",
    (
        "code",
        "kind",
        "location",
        "material",
        "cap_height_mm",
        "viewing_distance_m",
        "area_m2_tenths",
    ),
)
list_signs = commands.lister("signs", order="code", filters=("kind", "status"))


@commands.options("sign_id", "inspected_at", "condition")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a sign; damage and illegibility are flagged exactly."""
    sign = ctx.store.get("signs", commands.require_int(args, "sign_id"))
    commands.require_date(args, "inspected_at")
    condition = commands.require(args, "condition")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "sign_inspections",
            {
                "sign_id": sign["id"],
                "inspected_at": args["inspected_at"],
                "inspector": ctx.actor.name,
                "condition": condition,
            },
        )
        changes: Record = {"last_inspected_at": args["inspected_at"]}
        if condition in ("damaged", "missing"):
            changes["status"] = condition
        ctx.store.update("signs", int(sign["id"]), changes)
    entry["legible"] = is_legible(int(sign["cap_height_mm"]), int(sign["viewing_distance_m"]))
    entry["critical"] = sign["kind"] == "fire_exit" and condition in ("damaged", "missing")
    return entry


@commands.options("id", "at")
def restore(ctx: commands.Context, args: commands.Args) -> Record:
    """Return a repaired or replaced sign to place (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition("signs", commands.require_int(args, "id"), "in_place")


@commands.options("sign_id")
def quote(ctx: commands.Context, args: commands.Args) -> Record:
    """Replacement quote and legibility for one sign."""
    sign = ctx.store.get("signs", commands.require_int(args, "sign_id"))
    return {
        "code": sign["code"],
        "kind": sign["kind"],
        "legible": is_legible(int(sign["cap_height_mm"]), int(sign["viewing_distance_m"])),
        "required_cap_height_mm": required_cap_height_mm(int(sign["viewing_distance_m"])),
        "replacement_cents": replacement_cents(int(sign["area_m2_tenths"]), str(sign["material"])),
    }


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Signs past their inspection interval, explicit date."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for sign in ctx.store.list("signs"):
        if sign["status"] == "removed":
            continue
        interval = INSPECT_DAYS.get(str(sign["kind"]), DEFAULT_INSPECT_DAYS)
        last = sign.get("last_inspected_at")
        if last is None:
            rows.append(
                {
                    "code": sign["code"],
                    "kind": sign["kind"],
                    "last_inspected_at": None,
                    "days_overdue": None,
                }
            )
        else:
            due = parse_ts(str(last)) + timedelta(days=interval)
            if due < at:
                rows.append(
                    {
                        "code": sign["code"],
                        "kind": sign["kind"],
                        "last_inspected_at": last,
                        "days_overdue": (at - due).days,
                    }
                )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Sign condition and replacement liability (manager)."""
    signs = ctx.store.list("signs")
    inspections = commands.window_rows(
        ctx.store, "sign_inspections", "inspected_at", args, status="recorded"
    )
    live = [s for s in signs if s["status"] != "removed"]
    return {
        "signs": len(live),
        "damaged": commands.count_where(live, "status", "damaged"),
        "missing": commands.count_where(live, "status", "missing"),
        "illegible": sum(
            1 for s in live if not is_legible(int(s["cap_height_mm"]), int(s["viewing_distance_m"]))
        ),
        "inspections": len(inspections),
        "replacement_liability_cents": sum(
            replacement_cents(int(s["area_m2_tenths"]), str(s["material"]))
            for s in live
            if s["status"] in ("damaged", "missing")
        ),
        "by_kind": {kind: commands.count_where(live, "kind", kind) for kind in SIGN_KINDS},
    }


COMMANDS = (
    commands.cmd("signage catalogue", "Kinds and legibility rule.", catalogue),
    commands.cmd("signage signs", "List signs.", list_signs),
    commands.cmd("signage quote", "Replacement quote for a sign.", quote),
    commands.cmd("signage add", "Add a sign (manager).", add_sign),
    commands.cmd("signage inspect", "Inspect a sign.", inspect),
    commands.cmd("signage restore", "Restore a sign (manager).", restore),
    commands.cmd("signage overdue", "Signs past inspection.", overdue),
    commands.cmd("signage summary", "Signage summary (manager).", summary),
)
