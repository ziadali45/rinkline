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
from rinkline.errors import ValidationError
from rinkline.jerseys_domain import BATCH_SPEC as BATCH_SPEC
from rinkline.jerseys_domain import CONDITIONS as CONDITIONS
from rinkline.jerseys_domain import (
    DAMAGE_FEE_CENTS,
    DEFAULT_DEPOSIT_CENTS,
    GARMENTS,
    LATE_FEE_CENTS_PER_DAY,
    SIZES,
)
from rinkline.jerseys_domain import ISSUE_SPEC as ISSUE_SPEC
from rinkline.jerseys_domain import ITEM_SPEC as ITEM_SPEC
from rinkline.jerseys_domain import SPECS as SPECS
from rinkline.jerseys_domain import settlement_cents as settlement_cents
from rinkline.store import Record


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
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    return {
        "garments": ctx.store.count("kit_items"),
        "available": ctx.store.count("kit_items", {"status": "available"}),
        "issued_now": ctx.store.count("kit_items", {"status": "issued"}),
        "deposits_held_cents": window.total(
            "kit_issues", "deposit_cents", "issued_at", status="issued"
        ),
        "charged_cents": window.total("kit_issues", "charged_cents", "issued_at"),
        "refunded_cents": window.total("kit_issues", "refund_cents", "issued_at"),
        "laundry_cost_cents": window.total("laundry_batches", "cost_cents", "sent_at"),
        "laundry_pieces_missing": window.total(
            "laundry_batches", "pieces_sent", "sent_at", status="returned"
        )
        - window.total("laundry_batches", "pieces_returned", "sent_at", status="returned"),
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
