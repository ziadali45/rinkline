"""Protective gear hire: helmets, pads, gloves, sticks, goalie kits.

Skate pairs have their own register in ``rentals``; this slice owns
the protective kit a skater without their own needs to be allowed
on the ice at all.

Rules unique to this slice:
- Each kind prices per started day and carries a fixed deposit in
  exact cents (helmet 400/day, 3000 deposit; goalie kit 1500/day,
  20000 deposit). Replacement value is recorded per item and caps
  what a lost item can be charged.
- A hire runs at most seven days to an explicit due date. Late
  return fees accrue per started hour past due and are capped at
  the deposit, so the worst case is known before the kit leaves.
- Damage fees are stated at return and may not pass the deposit;
  a damaged return sends the item to maintenance, not back to the
  available shelf. Marking an item lost charges the lesser of
  replacement value and deposit-plus-fees already owed.
- Items move available -> hired -> available/maintenance/retired
  only through hire and return, in the same transaction, so the
  shelf count and the hire record cannot disagree.
- Customer names are personal: hire reads need an operator, the
  revenue summary a manager; the shelf list and quote are public.
"""

from __future__ import annotations

import math

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, money, ref, stamp, status, text

# kind -> (fee_cents_per_day, deposit_cents, late_cents_per_hour)
KIND_TERMS: dict[str, tuple[int, int, int]] = {
    "helmet": (400, 3_000, 100),
    "pads": (600, 5_000, 150),
    "gloves": (300, 2_500, 75),
    "stick": (500, 4_000, 125),
    "goalie_kit": (1_500, 20_000, 400),
}
CONDITIONS = ("new", "good", "worn", "damaged")
MAX_HIRE_DAYS = 7.0
MIN_HIRE_MINUTES = 30.0


def kind_terms(kind: str) -> tuple[int, int, int]:
    try:
        return KIND_TERMS[kind]
    except KeyError:
        kinds = ", ".join(sorted(KIND_TERMS))
        raise ValidationError(f"gear kind must be one of {kinds}: {kind!r}") from None


def hire_fee_cents(kind: str, hired_at: str, due_at: str) -> int:
    """Fee per started day between two explicit stamps."""
    per_day, _deposit, _late = kind_terms(kind)
    minutes = minutes_between(parse_ts(hired_at, "hired_at"), parse_ts(due_at, "due_at"))
    if minutes < MIN_HIRE_MINUTES:
        raise ValidationError(f"gear hire must run at least {MIN_HIRE_MINUTES:g} minutes")
    if minutes > MAX_HIRE_DAYS * 24 * 60:
        raise ValidationError(f"gear hire may not pass {MAX_HIRE_DAYS:g} days")
    return math.ceil(minutes / (24 * 60)) * per_day


def late_fee_cents(kind: str, due_at: str, returned_at: str) -> int:
    """Per started hour late, capped at the kind's deposit."""
    _per_day, deposit, per_hour = kind_terms(kind)
    overdue = minutes_between(parse_ts(due_at), parse_ts(returned_at, "returned_at"))
    if overdue <= 0:
        return 0
    return min(deposit, math.ceil(overdue / 60) * per_hour)


def _validate_item(_store: Store, values: Record) -> None:
    kind_terms(str(values["kind"]))
    if int(values["replacement_cents"]) < 1:
        raise ValidationError("replacement_cents must be at least 1")


def _validate_hire(store: Store, values: Record) -> None:
    item = store.get("gear_items", int(values["item_id"]))
    if item["status"] != "available":
        raise ConflictError(f"gear item {item['code']!r} is {item['status']}, not hireable")
    require_order(parse_ts(str(values["hired_at"])), parse_ts(str(values["due_at"])), "gear hire")
    _fee, deposit, _late = kind_terms(str(item["kind"]))
    values["deposit_cents"] = deposit
    values["hire_fee_cents"] = hire_fee_cents(
        str(item["kind"]), str(values["hired_at"]), str(values["due_at"])
    )


ITEM_SPEC = Spec(
    table="gear_items",
    fields=(
        text("code", 40),
        text("kind", choices=tuple(KIND_TERMS)),
        text("size_label", 20, required=False, default=""),
        text("condition", choices=CONDITIONS, default="good"),
        money("replacement_cents", default=0),
        status("available", ("available", "hired", "maintenance", "retired", "lost")),
    ),
    unique=("code",),
    transitions={
        "available": ("hired", "maintenance", "retired"),
        "hired": ("available", "maintenance", "lost"),
        "maintenance": ("available", "retired"),
    },
    validate=_validate_item,
)

HIRE_SPEC = Spec(
    table="gear_hires",
    fields=(
        ref("item_id"),
        text("customer_name"),
        stamp("hired_at"),
        stamp("due_at"),
        stamp("returned_at", required=False),
        money("deposit_cents", default=0),
        money("hire_fee_cents", default=0),
        money("damage_fee_cents", default=0),
        money("late_fee_cents", default=0),
        status("out", ("out", "returned", "lost")),
    ),
    transitions={"out": ("returned", "lost")},
    before_create=_validate_hire,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, HIRE_SPEC)}

add_item = commands.creator(
    "gear_items", ("code", "kind", "size_label", "condition", "replacement_cents")
)
list_items = commands.lister("gear_items", order="code", filters=("kind", "status", "condition"))
list_hires = commands.lister(
    "gear_hires", order="due_at", filters=("status",), int_filters=("item_id",)
)
retire_item = commands.transitioner("gear_items", "retired")


@commands.options("kind", "hired_at", "due_at")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    kind = commands.require(args, "kind")
    _per_day, deposit, per_hour = kind_terms(kind)
    return {
        "kind": kind,
        "hire_fee_cents": hire_fee_cents(
            kind, commands.require(args, "hired_at"), commands.require(args, "due_at")
        ),
        "deposit_cents": deposit,
        "late_cents_per_hour": per_hour,
    }


@commands.options("item_id", "customer_name", "hired_at", "due_at")
def hire(ctx: commands.Context, args: commands.Args) -> Record:
    with ctx.store.transaction():
        entry = ctx.store.create(
            "gear_hires",
            {
                "item_id": commands.require_int(args, "item_id"),
                "customer_name": commands.require(args, "customer_name"),
                "hired_at": commands.require(args, "hired_at"),
                "due_at": commands.require(args, "due_at"),
            },
        )
        ctx.store.transition("gear_items", int(entry["item_id"]), "hired")
    entry["total_due_cents"] = int(entry["hire_fee_cents"]) + int(entry["deposit_cents"])
    return entry


@commands.options("id", "returned_at", "damage_fee_cents")
def return_gear(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "gear_hires", args, ("out",), "hire #{id} is {status}")
    returned_at = commands.require(args, "returned_at")
    if parse_ts(returned_at) < parse_ts(str(entry["hired_at"])):
        raise ValidationError("returned_at is before the hire started")
    damage = commands.optional_int(args, "damage_fee_cents", 0)
    if damage < 0 or damage > int(entry["deposit_cents"]):
        raise ValidationError(
            f"damage_fee_cents must be 0-{entry['deposit_cents']} (the deposit): {damage}"
        )
    item = ctx.store.get("gear_items", int(entry["item_id"]))
    late = late_fee_cents(str(item["kind"]), str(entry["due_at"]), returned_at)
    with ctx.store.transaction():
        done = ctx.store.transition(
            "gear_hires",
            int(entry["id"]),
            "returned",
            {
                "returned_at": returned_at,
                "damage_fee_cents": damage,
                "late_fee_cents": late,
            },
        )
        ctx.store.update(
            "gear_items",
            int(item["id"]),
            {
                "status": "maintenance" if damage else "available",
                "condition": "damaged" if damage else item["condition"],
            },
        )
    done["deposit_refund_cents"] = max(0, int(entry["deposit_cents"]) - damage - late)
    done["extra_owed_cents"] = max(0, damage + late - int(entry["deposit_cents"]))
    return done


@commands.options("id", "at")
def mark_lost(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(ctx, "gear_hires", args, ("out",), "hire #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["due_at"])):
        raise ConflictError(f"hire is due at {entry['due_at']}; not lost yet")
    item = ctx.store.get("gear_items", int(entry["item_id"]))
    charge = min(int(item["replacement_cents"]), int(entry["deposit_cents"]))
    with ctx.store.transaction():
        done = ctx.store.transition(
            "gear_hires",
            int(entry["id"]),
            "lost",
            {"returned_at": args["at"], "damage_fee_cents": charge},
        )
        ctx.store.transition("gear_items", int(item["id"]), "lost")
    done["lost_charge_cents"] = charge
    done["replacement_cents"] = item["replacement_cents"]
    done["deposit_refund_cents"] = int(entry["deposit_cents"]) - charge
    return done


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for row in ctx.store.list("gear_hires", where={"status": "out"}, order="due_at"):
        due = parse_ts(str(row["due_at"]))
        if due < at:
            item = ctx.store.get("gear_items", int(row["item_id"]))
            row["code"] = item["code"]
            row["kind"] = item["kind"]
            row["hours_overdue"] = round((at - due).total_seconds() / 3600, 1)
            row["late_fee_so_far_cents"] = late_fee_cents(
                str(item["kind"]), str(row["due_at"]), args["at"]
            )
            rows.append(row)
    return rows


@commands.options("id")
def send_maintenance(ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.get_guarded(ctx, "gear_items", args, ("available",), "item #{id} is {status}")
    return ctx.store.transition("gear_items", int(item["id"]), "maintenance")


@commands.options("id", "condition")
def back_in_service(ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.get_guarded(ctx, "gear_items", args, ("maintenance",), "item #{id} is {status}")
    condition = args.get("condition", "good")
    if condition not in CONDITIONS or condition == "damaged":
        raise ValidationError(f"condition after repair must be new, good, or worn: {condition!r}")
    return ctx.store.update(
        "gear_items", int(item["id"]), {"status": "available", "condition": condition}
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Hire revenue by kind over a window (manager)."""
    start, end = commands.date_window(args)
    items = {int(row["id"]): row for row in ctx.store.list("gear_items")}
    by_kind: dict[str, Record] = {}
    for row in ctx.store.list("gear_hires", order="hired_at"):
        if not start <= parse_ts(str(row["hired_at"])) < end:
            continue
        kind = str(items[int(row["item_id"])]["kind"])
        bucket = by_kind.setdefault(
            kind, {"hires": 0, "fee_cents": 0, "damage_cents": 0, "late_cents": 0}
        )
        bucket["hires"] += 1
        bucket["fee_cents"] += int(row["hire_fee_cents"])
        bucket["damage_cents"] += int(row["damage_fee_cents"])
        bucket["late_cents"] += int(row["late_fee_cents"])
    return {
        "by_kind": by_kind,
        "fee_cents": sum(int(bucket["fee_cents"]) for bucket in by_kind.values()),
        "items_by_status": commands.by_status(list(items.values())),
    }


COMMANDS = (
    commands.cmd("gear add", "Add a gear item (manager).", add_item),
    commands.cmd("gear list", "List gear items and shelf state.", list_items),
    commands.cmd("gear quote", "Hire fee and deposit for a kind.", quote),
    commands.cmd("gear hire", "Hire an item out against its deposit.", hire),
    commands.cmd("gear hires", "List hires (names sensitive).", list_hires),
    commands.cmd("gear return", "Return gear; late and damage fees.", return_gear),
    commands.cmd("gear lost", "Mark an overdue hire lost.", mark_lost),
    commands.cmd("gear overdue", "Hires past due at a date.", overdue),
    commands.cmd("gear maintenance", "Send an available item to maintenance.", send_maintenance),
    commands.cmd("gear back-in-service", "Return a repaired item to the shelf.", back_in_service),
    commands.cmd("gear retire", "Retire a gear item (manager).", retire_item),
    commands.cmd("gear summary", "Hire revenue by kind (manager).", summary),
)
