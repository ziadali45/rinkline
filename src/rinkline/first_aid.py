"""First aid: treatment logs, supply stock, and follow-up discipline.

The ``first_aid_supplies``/``first_aid_logs`` tables shipped in
migration 43 before this slice existed; this module is their owner.

Rules unique to this slice:
- A treatment that consumes supplies decrements stock in the same
  transaction that records it, and refuses expired or retired
  supplies: a dressing past its date is not a dressing.
- Head injuries and suspected fractures always get a follow-up
  stamp (24h and 72h after treatment) whether the responder
  remembers to ask for one or not; other treatments may carry an
  explicit follow-up. Due follow-ups are listed at an explicit
  date, never against a hidden clock.
- The responder is the authenticated actor, stamped server-side,
  so a treatment record cannot be attributed to someone else.
- A log may reference a safety incident; when it does, the
  incident must exist. Patient names are personal data: log reads
  and the summary need a manager, while supply stock is operator
  work and the due list (ids and times, no names) is operator too.
- Expired supplies are swept to ``expired`` at an explicit date so
  the shelf count stops pretending they are usable.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

UNITS = ("each", "box", "pack", "bottle", "pair")
TREATMENTS = (
    "cut",
    "sprain",
    "head_injury",
    "fracture_suspected",
    "illness",
    "other",
)
# Hours after treatment by which a follow-up must happen.
FOLLOW_UP_HOURS = {"head_injury": 24, "fracture_suspected": 72}
MAX_SUPPLY_UNITS = 50


def follow_up_for(treatment: str, treated_at: str, explicit: str | None) -> str | None:
    """Follow-up stamp: explicit wins, serious treatments default."""
    treated = parse_ts(treated_at, "treated_at")
    if explicit:
        follow = parse_ts(explicit, "follow_up_at")
        if follow <= treated:
            raise ValidationError("follow_up_at must be after treated_at")
        return format_ts(follow)
    hours = FOLLOW_UP_HOURS.get(treatment)
    if hours is None:
        return None
    return format_ts(treated + timedelta(hours=hours))


def _validate_supply(_store: Store, values: Record) -> None:
    if values["expires_at"] is not None:
        parse_ts(str(values["expires_at"]), "expires_at")


def _validate_log(store: Store, values: Record) -> None:
    if values["incident_id"] is not None:
        store.get("safety_incidents", int(values["incident_id"]))
    units = int(values["supply_units"])
    if units > MAX_SUPPLY_UNITS:
        raise ValidationError(f"supply_units may not pass {MAX_SUPPLY_UNITS}: {units}")
    if values["supply_id"] is None:
        if units:
            raise ValidationError("supply_units needs a supply_id")
    else:
        supply = store.get("first_aid_supplies", int(values["supply_id"]))
        if supply["status"] != "active":
            raise ConflictError(f"supply #{supply['id']} is {supply['status']}, not usable")
        if supply["expires_at"] and parse_ts(str(values["treated_at"])) > parse_ts(
            str(supply["expires_at"])
        ):
            raise ConflictError(f"supply {supply['name']!r} expired at {supply['expires_at']}")
        if units > int(supply["stock"]):
            raise ConflictError(
                f"only {supply['stock']} x {supply['name']!r} in stock, cannot use {units}"
            )
    values["follow_up_at"] = follow_up_for(
        str(values["treatment"]),
        str(values["treated_at"]),
        str(values["follow_up_at"]) if values["follow_up_at"] else None,
    )


SUPPLY_SPEC = Spec(
    table="first_aid_supplies",
    fields=(
        text("name"),
        text("unit", choices=UNITS, default="each"),
        count("stock", maximum=100_000, default=0),
        count("reorder_level", maximum=10_000, default=0),
        stamp("expires_at", required=False),
        status("active", ("active", "expired", "retired")),
    ),
    unique=("name",),
    transitions={"active": ("expired", "retired")},
    validate=_validate_supply,
)

LOG_SPEC = Spec(
    table="first_aid_logs",
    fields=(
        ref("incident_id", required=False),
        text("patient_name"),
        stamp("treated_at"),
        text("responder_name"),
        text("treatment", choices=TREATMENTS),
        ref("supply_id", required=False),
        count("supply_units", maximum=MAX_SUPPLY_UNITS, default=0),
        stamp("follow_up_at", required=False),
        status("treated", ("treated", "follow_up_done", "referred", "closed")),
        text("notes", 300, required=False, default=""),
    ),
    transitions={
        "treated": ("follow_up_done", "referred", "closed"),
        "follow_up_done": ("referred", "closed"),
        "referred": ("closed",),
    },
    before_create=_validate_log,
)

SPECS = {spec.table: spec for spec in (SUPPLY_SPEC, LOG_SPEC)}

add_supply = commands.creator(
    "first_aid_supplies", ("name", "unit", "stock", "reorder_level", "expires_at")
)
list_supplies = commands.lister("first_aid_supplies", order="name", filters=("status", "unit"))
retire_supply = commands.transitioner("first_aid_supplies", "retired")


@commands.options("id", "quantity")
def restock_supply(ctx: commands.Context, args: commands.Args) -> Record:
    supply = commands.get_guarded(
        ctx, "first_aid_supplies", args, ("active",), "supply #{id} is {status}"
    )
    quantity = commands.require_int(args, "quantity")
    if quantity < 1:
        raise ValidationError("restock quantity must be at least 1")
    return ctx.store.update(
        "first_aid_supplies",
        int(supply["id"]),
        {"stock": int(supply["stock"]) + quantity},
    )


@commands.options()
def low_stock(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    rows: list[Record] = []
    for row in ctx.store.list("first_aid_supplies", where={"status": "active"}, order="name"):
        if int(row["stock"]) <= int(row["reorder_level"]):
            row["shortfall"] = int(row["reorder_level"]) - int(row["stock"]) + 1
            rows.append(row)
    return rows


@commands.options("at", "days")
def expiring_supplies(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Active supplies expiring within N days of an explicit date."""
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    for row in ctx.store.list("first_aid_supplies", where={"status": "active"}, order="name"):
        if row["expires_at"] and at <= parse_ts(str(row["expires_at"])) <= horizon:
            row["days_left"] = (parse_ts(str(row["expires_at"])) - at).days
            rows.append(row)
    return rows


@commands.options("at")
def sweep_expired(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Move supplies past expiry at an explicit date to ``expired``."""
    at = commands.require_date(args, "at")
    swept: list[Record] = []
    with ctx.store.transaction():
        for row in ctx.store.list("first_aid_supplies", where={"status": "active"}):
            if row["expires_at"] and parse_ts(str(row["expires_at"])) < at:
                swept.append(ctx.store.transition("first_aid_supplies", int(row["id"]), "expired"))
    return swept


COMMANDS = (
    commands.cmd("firstaid supply-add", "Add a first-aid supply (manager).", add_supply),
    commands.cmd("firstaid supplies", "List first-aid supplies.", list_supplies),
    commands.cmd("firstaid supply-restock", "Restock a supply.", restock_supply),
    commands.cmd("firstaid supply-retire", "Retire a supply line (manager).", retire_supply),
    commands.cmd("firstaid low-stock", "Supplies at or under reorder level.", low_stock),
    commands.cmd("firstaid expiring", "Supplies expiring within N days.", expiring_supplies),
    commands.cmd("firstaid sweep", "Expire supplies past their date.", sweep_expired),
)


log_treatment: Callable[..., Record]
show_log: Callable[..., Record]
record_follow_up: Callable[..., Record]
treatment_summary: Callable[..., Record]

_MOVED = (
    "log_treatment",
    "list_logs",
    "show_log",
    "follow_ups_due",
    "record_follow_up",
    "treatment_summary",
)


def __getattr__(name: str) -> Any:
    """Re-export handlers moved to first_aid_logs without a cycle."""
    if name in _MOVED:
        from rinkline import first_aid_logs

        return getattr(first_aid_logs, name)
    raise AttributeError(name)
