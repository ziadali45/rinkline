"""Spectator seating: sections, accessible seats, and seat faults.

Rules unique to this slice:
- A section's capacity is rows times seats per row, computed,
  never typed twice. Accessible seats are part of that capacity,
  and a section open to the public must keep at least one percent
  of its seats accessible (rounded up), checked when the section
  is created and when seats are taken out of service.
- Individual seat faults (broken shell, loose fixing, torn pad)
  name the seat by row and number inside the section; a seat with
  an open fault is out of the sellable count until a repair
  closes the fault with a date.
- Sellable capacity is therefore a derived number per section:
  capacity minus open faults minus seats held for segregation,
  and the capacity report is viewer-safe because it names no one.
- A section closed for refurbishment keeps its fault history;
  reopening needs no open safety faults (loose fixings), though
  cosmetic faults may stay open.
- Section register and capacity are viewer-safe. Reporting a
  fault needs an operator; repairs and closures need a manager.
"""

from __future__ import annotations

import math

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

FAULT_KINDS = ("broken_shell", "loose_fixing", "torn_pad", "graffiti", "missing_number")
SAFETY_FAULTS = ("broken_shell", "loose_fixing")
ACCESSIBLE_MIN_PCT = 1


def section_capacity(rows: int, seats_per_row: int) -> int:
    if rows < 1 or seats_per_row < 1:
        raise ValidationError("a section has at least one row of one seat")
    return rows * seats_per_row


def accessible_minimum(capacity: int) -> int:
    """One percent of capacity, rounded up, at least one seat."""
    return max(1, math.ceil(capacity * ACCESSIBLE_MIN_PCT / 100))


def _validate_section(_store: Store, values: Record) -> None:
    capacity = section_capacity(int(values["row_count"]), int(values["seats_per_row"]))
    accessible = int(values["accessible_seats"])
    if accessible > capacity:
        raise ValidationError("accessible seats cannot exceed the section capacity")
    if values["status"] == "open" and accessible < accessible_minimum(capacity):
        raise ValidationError(
            f"an open section keeps at least {accessible_minimum(capacity)} "
            f"accessible seats of {capacity}"
        )
    if int(values["segregated_seats"]) > capacity - accessible:
        raise ValidationError("segregated seats cannot swallow the accessible seats")


def _validate_fault(store: Store, values: Record) -> None:
    section = store.get("seat_sections", int(values["section_id"]))
    if int(values["row_number"]) > int(section["row_count"]):
        raise ValidationError(f"section {section['name']} has {section['row_count']} rows")
    if int(values["seat_number"]) > int(section["seats_per_row"]):
        raise ValidationError(
            f"section {section['name']} rows hold {section['seats_per_row']} seats"
        )
    if values["status"] == "open":
        for other in store.list("seat_faults", where={"section_id": section["id"]}):
            if (
                other["status"] == "open"
                and int(other["row_number"]) == int(values["row_number"])
                and int(other["seat_number"]) == int(values["seat_number"])
                and values.get("id") != other["id"]
            ):
                raise ConflictError(
                    f"seat row {values['row_number']} number {values['seat_number']} "
                    f"already has open fault #{other['id']}"
                )


SECTION_SPEC = Spec(
    table="seat_sections",
    fields=(
        text("name", max_length=60),
        count("row_count", minimum=1, maximum=100),
        count("seats_per_row", minimum=1, maximum=200),
        count("accessible_seats", maximum=10_000, default=0),
        count("segregated_seats", maximum=10_000, default=0),
        status("open", ("open", "closed", "retired")),
    ),
    unique=("name",),
    transitions={"open": ("closed", "retired"), "closed": ("open", "retired")},
    validate=_validate_section,
)

FAULT_SPEC = Spec(
    table="seat_faults",
    fields=(
        ref("section_id"),
        count("row_number", minimum=1, maximum=100),
        count("seat_number", minimum=1, maximum=200),
        text("kind", choices=FAULT_KINDS),
        stamp("reported_at"),
        stamp("repaired_at", required=False),
        text("repair_note", max_length=200, required=False),
        status("open", ("open", "repaired", "written_off")),
    ),
    transitions={"open": ("repaired", "written_off")},
    validate=_validate_fault,
)

SPECS = {spec.table: spec for spec in (SECTION_SPEC, FAULT_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Fault kinds and the accessible-seat rule; viewer-safe."""
    return {
        "fault_kinds": list(FAULT_KINDS),
        "safety_faults": list(SAFETY_FAULTS),
        "accessible_min_pct": ACCESSIBLE_MIN_PCT,
    }


add_section = commands.creator(
    "seat_sections", ("name", "row_count", "seats_per_row", "accessible_seats", "segregated_seats")
)
list_sections = commands.lister("seat_sections", order="name", filters=("status",))
list_faults = commands.lister("seat_faults", order="reported_at", filters=("kind", "status"))


def _open_faults(store: Store, section_id: int) -> list[Record]:
    return [
        row
        for row in store.list("seat_faults", where={"section_id": section_id})
        if row["status"] == "open"
    ]


def _capacity_row(store: Store, section: Record) -> Record:
    capacity = section_capacity(int(section["row_count"]), int(section["seats_per_row"]))
    faults = _open_faults(store, int(section["id"]))
    sellable = 0
    if section["status"] == "open":
        sellable = capacity - len(faults) - int(section["segregated_seats"])
    return {
        "name": section["name"],
        "status": section["status"],
        "capacity": capacity,
        "accessible_seats": section["accessible_seats"],
        "accessible_minimum": accessible_minimum(capacity),
        "open_faults": len(faults),
        "safety_faults": sum(1 for row in faults if row["kind"] in SAFETY_FAULTS),
        "sellable": max(0, sellable),
    }


@commands.options()
def capacity(ctx: commands.Context, _args: commands.Args) -> Record:
    """Sellable capacity per section; no names, viewer-safe."""
    rows = [_capacity_row(ctx.store, row) for row in ctx.store.list("seat_sections", order="name")]
    return {
        "sections": rows,
        "total_capacity": sum(int(row["capacity"]) for row in rows),
        "total_sellable": sum(int(row["sellable"]) for row in rows),
        "total_accessible": sum(int(row["accessible_seats"]) for row in rows),
    }


@commands.options("section_id", "row_number", "seat_number", "kind", "reported_at")
def report_fault(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "seat_faults",
        {
            "section_id": commands.require_int(args, "section_id"),
            "row_number": commands.require_int(args, "row_number"),
            "seat_number": commands.require_int(args, "seat_number"),
            "kind": commands.require(args, "kind"),
            "reported_at": commands.require(args, "reported_at"),
        },
    )


@commands.options("id", "at", "repair_note")
def repair(ctx: commands.Context, args: commands.Args) -> Record:
    fault = commands.get_guarded(ctx, "seat_faults", args, ("open",), "fault #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(fault["reported_at"])):
        raise ValidationError("repair is before the fault was reported")
    note = commands.require(args, "repair_note")
    return ctx.store.transition(
        "seat_faults",
        int(fault["id"]),
        "repaired",
        {"repaired_at": args["at"], "repair_note": note},
    )


@commands.options("id", "at")
def write_off(ctx: commands.Context, args: commands.Args) -> Record:
    fault = commands.get_guarded(ctx, "seat_faults", args, ("open",), "fault #{id} is {status}")
    commands.require_date(args, "at")
    if str(fault["kind"]) in SAFETY_FAULTS:
        raise ConflictError("a safety fault is repaired, never written off")
    return ctx.store.transition("seat_faults", int(fault["id"]), "written_off")


@commands.options("id", "status", "at")
def section_status(ctx: commands.Context, args: commands.Args) -> Record:
    commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("open", "closed", "retired"):
        raise ValidationError(f"unknown section status {target!r}")
    section = ctx.store.get("seat_sections", commands.require_int(args, "id"))
    if target == "open" and section["status"] == "closed":
        safety = [
            row
            for row in _open_faults(ctx.store, int(section["id"]))
            if row["kind"] in SAFETY_FAULTS
        ]
        if safety:
            raise ConflictError(
                f"section has {len(safety)} open safety fault(s); repair before reopening"
            )
    return ctx.store.transition("seat_sections", int(section["id"]), target)


@commands.options("at", "days")
def ageing(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open faults older than N days, oldest first (manager)."""
    at, days, _horizon = commands.horizon(args, default_days=30)
    names = {int(row["id"]): str(row["name"]) for row in ctx.store.list("seat_sections")}
    rows: list[Record] = []
    for fault in ctx.store.list("seat_faults", where={"status": "open"}, order="reported_at"):
        age = (at - parse_ts(str(fault["reported_at"]))).days
        if age > days:
            rows.append(
                {
                    "section": names.get(int(fault["section_id"]), "?"),
                    "row_number": fault["row_number"],
                    "seat_number": fault["seat_number"],
                    "kind": fault["kind"],
                    "age_days": age,
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "seat_faults", "reported_at", args)
    by_kind: dict[str, int] = {}
    for row in rows:
        by_kind[str(row["kind"])] = by_kind.get(str(row["kind"]), 0) + 1
    report = capacity(ctx, {})
    return {
        "faults_reported": len(rows),
        "by_kind": by_kind,
        "by_status": commands.by_status(rows),
        "total_sellable": report["total_sellable"],
        "sections_open": ctx.store.count("seat_sections", where={"status": "open"}),
    }


COMMANDS = (
    commands.cmd("seating catalogue", "Fault kinds and seat rules.", catalogue),
    commands.cmd("seating section-add", "Add a seat section (manager).", add_section),
    commands.cmd("seating sections", "List seat sections.", list_sections),
    commands.cmd("seating capacity", "Sellable capacity per section.", capacity),
    commands.cmd("seating fault", "Report a seat fault.", report_fault),
    commands.cmd("seating faults", "List seat faults (manager).", list_faults),
    commands.cmd("seating repair", "Repair a seat fault (manager).", repair),
    commands.cmd("seating write-off", "Write off a cosmetic fault (manager).", write_off),
    commands.cmd("seating section-status", "Close or reopen a section (manager).", section_status),
    commands.cmd("seating ageing", "Old open faults (manager).", ageing),
    commands.cmd("seating summary", "Fault and capacity totals (manager).", summary),
)
