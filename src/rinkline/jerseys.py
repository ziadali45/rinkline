"""Team kits: numbered jerseys issued against a deposit.

Rules unique to this slice:
- A shirt number belongs to one live garment per team and kind.
  Two active home jerseys numbered nine is a data error the store
  refuses, while a retired nine frees the number for its successor.
- Issue is against a deposit and a due date. Return settles the
  deposit exactly: late days at a fixed daily fee plus a damage
  charge by condition, capped at the deposit, with the refund as
  its own recorded number rather than a shrug.
- A garment's status follows its issue: issued, then laundry or
  repair or back to available on return, decided by the returned
  condition. Lost garments stay lost until a manager retires them.
- Laundry goes out in counted batches; a batch returned short is
  recorded short, with the missing pieces named by the difference.
- The kit catalogue is viewer-safe. Issuing and returning need an
  operator; adding garments, laundry money, and the deposit
  summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

GARMENTS = ("home_jersey", "away_jersey", "practice_jersey", "socks", "shell_pants")
SIZES = ("youth_s", "youth_m", "youth_l", "adult_s", "adult_m", "adult_l", "adult_xl", "goalie")
CONDITIONS = ("good", "worn", "torn", "stained", "lost")
DAMAGE_FEE_CENTS = {"good": 0, "worn": 0, "torn": 2_500, "stained": 1_000, "lost": 10_000}
LATE_FEE_CENTS_PER_DAY = 200
DEFAULT_DEPOSIT_CENTS = 5_000


def settlement_cents(deposit_cents: int, due_at: str, returned_at: str, condition: str) -> Record:
    """Exact deposit settlement: late fee plus damage, capped."""
    if condition not in DAMAGE_FEE_CENTS:
        raise ValidationError(f"unknown condition {condition!r}")
    late_days = max((parse_ts(returned_at, "returned_at") - parse_ts(due_at)).days, 0)
    late_fee = late_days * LATE_FEE_CENTS_PER_DAY
    damage = DAMAGE_FEE_CENTS[condition]
    charged = min(deposit_cents, late_fee + damage)
    return {
        "late_days": late_days,
        "late_fee_cents": late_fee,
        "damage_fee_cents": damage,
        "charged_cents": charged,
        "refund_cents": deposit_cents - charged,
    }


def _validate_item(store: Store, values: Record) -> None:
    if values["status"] == "retired":
        return
    for other in store.list("kit_items", where={"team_name": values["team_name"]}):
        if other["id"] == values.get("id") or other["status"] == "retired":
            continue
        if other["garment"] == values["garment"] and int(other["number"]) == int(values["number"]):
            raise ConflictError(
                f"{values['team_name']} already has a live {values['garment']} "
                f"numbered {values['number']}"
            )


def _validate_issue(store: Store, values: Record) -> None:
    item = store.get("kit_items", int(values["item_id"]))
    if "id" not in values and item["status"] != "available":
        raise ConflictError(f"garment #{item['id']} is {item['status']}")
    if parse_ts(str(values["due_at"])) <= parse_ts(str(values["issued_at"])):
        raise ValidationError("due_at must be after issued_at")
    if values["status"] == "returned" and not values.get("returned_at"):
        raise ValidationError("returned issues need returned_at")


def _validate_batch(_store: Store, values: Record) -> None:
    if int(values["pieces_returned"]) > int(values["pieces_sent"]):
        raise ValidationError("laundry cannot return more pieces than it took")
    if values["status"] == "returned" and not values.get("returned_at"):
        raise ValidationError("returned batches need returned_at")


ITEM_SPEC = Spec(
    table="kit_items",
    fields=(
        text("team_name", max_length=60),
        text("garment", choices=GARMENTS),
        text("size", choices=SIZES),
        count("number", minimum=1, maximum=99),
        text("condition", choices=CONDITIONS, default="good"),
        status("available", ("available", "issued", "laundry", "repair", "lost", "retired")),
    ),
    transitions={
        "available": ("issued", "laundry", "repair", "retired"),
        "issued": ("available", "laundry", "repair", "lost"),
        "laundry": ("available", "repair", "retired"),
        "repair": ("available", "retired"),
        "lost": ("retired",),
    },
    validate=_validate_item,
)

ISSUE_SPEC = Spec(
    table="kit_issues",
    fields=(
        ref("item_id"),
        text("player_name", max_length=80),
        stamp("issued_at"),
        stamp("due_at"),
        stamp("returned_at", required=False),
        money("deposit_cents", default=DEFAULT_DEPOSIT_CENTS),
        text("return_condition", choices=("", *CONDITIONS), required=False, default=""),
        money("charged_cents", default=0),
        money("refund_cents", default=0),
        status("issued", ("issued", "returned", "lost")),
    ),
    transitions={"issued": ("returned", "lost")},
    validate=_validate_issue,
)

BATCH_SPEC = Spec(
    table="laundry_batches",
    fields=(
        stamp("sent_at"),
        stamp("returned_at", required=False),
        count("pieces_sent", minimum=1, maximum=10_000),
        count("pieces_returned", maximum=10_000, default=0),
        money("cost_cents", default=0),
        text("vendor", max_length=60),
        status("sent", ("sent", "returned")),
    ),
    transitions={"sent": ("returned",)},
    validate=_validate_batch,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, ISSUE_SPEC, BATCH_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Garments, sizes, and fee schedule; viewer-safe."""
    return {
        "garments": list(GARMENTS),
        "sizes": list(SIZES),
        "damage_fee_cents": dict(DAMAGE_FEE_CENTS),
        "late_fee_cents_per_day": LATE_FEE_CENTS_PER_DAY,
        "default_deposit_cents": DEFAULT_DEPOSIT_CENTS,
    }


add_item = commands.creator("kit_items", ("team_name", "garment", "size", "number"))
list_items = commands.lister(
    "kit_items", order="number", filters=("team_name", "garment", "status")
)
list_issues = commands.lister("kit_issues", order="due_at", filters=("status",))


@commands.options("team_name")
def availability(ctx: commands.Context, args: commands.Args) -> Record:
    """Available garments by kind for one team; viewer-safe counts."""
    team = commands.require(args, "team_name")
    rows = ctx.store.list("kit_items", where={"team_name": team})
    by_garment: dict[str, Record] = {}
    for row in rows:
        bucket = by_garment.setdefault(str(row["garment"]), {"total": 0, "available": 0})
        bucket["total"] += 1
        bucket["available"] += 1 if row["status"] == "available" else 0
    return {"team_name": team, "by_garment": by_garment}


@commands.options("item_id", "player_name", "issued_at", "due_at", "deposit_cents")
def issue(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue one garment against a deposit until a due date."""
    commands.require_date(args, "issued_at")
    commands.require_date(args, "due_at")
    values: Record = {
        "item_id": commands.require_int(args, "item_id"),
        "player_name": commands.require(args, "player_name"),
        "issued_at": args["issued_at"],
        "due_at": args["due_at"],
    }
    if "deposit_cents" in args:
        values["deposit_cents"] = commands.require_int(args, "deposit_cents")
    with ctx.store.transaction():
        entry = ctx.store.create("kit_issues", values)
        ctx.store.transition("kit_items", int(values["item_id"]), "issued")
    return entry


@commands.options("id", "returned_at", "condition")
def return_item(ctx: commands.Context, args: commands.Args) -> Record:
    """Return a garment, settling its deposit exactly."""
    entry = commands.get_guarded(ctx, "kit_issues", args, ("issued",), "issue #{id} is {status}")
    condition = commands.require(args, "condition")
    settled = settlement_cents(
        int(entry["deposit_cents"]), str(entry["due_at"]), args["returned_at"], condition
    )
    item_target = {
        "good": "available",
        "worn": "laundry",
        "stained": "laundry",
        "torn": "repair",
        "lost": "lost",
    }[condition]
    with ctx.store.transaction():
        done = ctx.store.transition(
            "kit_issues",
            int(entry["id"]),
            "lost" if condition == "lost" else "returned",
            {
                "returned_at": args["returned_at"],
                "return_condition": condition,
                "charged_cents": settled["charged_cents"],
                "refund_cents": settled["refund_cents"],
            },
        )
        ctx.store.transition(
            "kit_items", int(entry["item_id"]), item_target, {"condition": condition}
        )
    done.update(settled)
    return done


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Issues past due at an explicit date, oldest first."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for entry in ctx.store.list("kit_issues", where={"status": "issued"}, order="due_at"):
        due = parse_ts(str(entry["due_at"]))
        if due < at:
            item = ctx.store.get("kit_items", int(entry["item_id"]))
            rows.append(
                {
                    "issue_id": entry["id"],
                    "player_name": entry["player_name"],
                    "team_name": item["team_name"],
                    "garment": item["garment"],
                    "number": item["number"],
                    "due_at": entry["due_at"],
                    "days_overdue": (at - due).days,
                }
            )
    return rows


@commands.options("sent_at", "pieces_sent", "vendor")
def laundry_send(ctx: commands.Context, args: commands.Args) -> Record:
    """Send a counted laundry batch (manager)."""
    commands.require_date(args, "sent_at")
    return ctx.store.create(
        "laundry_batches",
        {
            "sent_at": args["sent_at"],
            "pieces_sent": commands.require_int(args, "pieces_sent"),
            "vendor": commands.require(args, "vendor"),
        },
    )


@commands.options("id", "returned_at", "pieces_returned", "cost_cents")
def laundry_return(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a laundry batch back, short pieces visible."""
    entry = commands.get_guarded(ctx, "laundry_batches", args, ("sent",), "batch #{id} is {status}")
    commands.require_date(args, "returned_at")
    returned = commands.require_int(args, "pieces_returned")
    cost = commands.optional_int(args, "cost_cents", 0)
    if cost < 0:
        raise ValidationError("cost_cents must not be negative")
    done = ctx.store.transition(
        "laundry_batches",
        int(entry["id"]),
        "returned",
        {"returned_at": args["returned_at"], "pieces_returned": returned, "cost_cents": cost},
    )
    done["pieces_missing"] = int(entry["pieces_sent"]) - returned
    return done


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Deposits held, charges, and laundry cost (manager)."""
    issues = commands.window_rows(ctx.store, "kit_issues", "issued_at", args)
    batches = commands.window_rows(ctx.store, "laundry_batches", "sent_at", args)
    items = ctx.store.list("kit_items")
    return {
        "garments": len(items),
        "available": sum(1 for row in items if row["status"] == "available"),
        "issued_now": sum(1 for row in items if row["status"] == "issued"),
        "deposits_held_cents": sum(
            int(row["deposit_cents"]) for row in issues if row["status"] == "issued"
        ),
        "charged_cents": sum(int(row["charged_cents"]) for row in issues),
        "refunded_cents": sum(int(row["refund_cents"]) for row in issues),
        "laundry_cost_cents": sum(int(row["cost_cents"]) for row in batches),
        "laundry_pieces_missing": sum(
            int(row["pieces_sent"]) - int(row["pieces_returned"])
            for row in batches
            if row["status"] == "returned"
        ),
    }


COMMANDS = (
    commands.cmd("jerseys catalogue", "Garments and fee schedule.", catalogue),
    commands.cmd("jerseys availability", "Available kit by kind.", availability),
    commands.cmd("jerseys add", "Add a garment (manager).", add_item),
    commands.cmd("jerseys list", "List garments.", list_items),
    commands.cmd("jerseys issue", "Issue a garment.", issue),
    commands.cmd("jerseys return", "Return and settle deposit.", return_item),
    commands.cmd("jerseys issues", "List issues (manager).", list_issues),
    commands.cmd("jerseys overdue", "Overdue issues (manager).", overdue),
    commands.cmd("jerseys laundry-send", "Send laundry batch (manager).", laundry_send),
    commands.cmd("jerseys laundry-return", "Record laundry back (manager).", laundry_return),
    commands.cmd("jerseys summary", "Kit money summary (manager).", summary),
)
