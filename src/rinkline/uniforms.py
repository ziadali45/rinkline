"""Staff uniforms: issue, deposit, return, and replacement.

Rules unique to this slice:
- Each uniform item has a replacement cost in exact cents; the
  deposit taken at issue is half the cost rounded up, computed
  not typed, and refunded in full only when every issued item
  comes back wearable.
- A returned item is graded wearable, worn, or damaged. Worn
  items refund half the deposit share; damaged items refund
  nothing and the shortfall against replacement cost is stated.
- Sizes are real garment sizes; an issue records the size handed
  over, and a size exchange is a return plus a new issue so the
  stock count never drifts.
- Stock is counted per item and size: issuing the last medium
  jacket is fine, issuing the next one is refused.
- Staff names and deposits are sensitive: manager-only.
"""

from __future__ import annotations

import math
from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

SIZES = ("xs", "s", "m", "l", "xl", "xxl")
ITEMS = ("jacket", "trousers", "polo", "fleece", "hat", "gloves", "apron")
REPLACEMENT_CENTS = {
    "jacket": 9_000,
    "trousers": 5_000,
    "polo": 3_000,
    "fleece": 6_000,
    "hat": 1_500,
    "gloves": 2_000,
    "apron": 2_500,
}
GRADES = ("wearable", "worn", "damaged")
DEPOSIT_FRACTION = 0.5


def deposit_cents(item: str) -> int:
    try:
        cost = REPLACEMENT_CENTS[item]
    except KeyError:
        raise ValidationError(f"unknown uniform item {item!r}") from None
    return math.ceil(cost * DEPOSIT_FRACTION)


def refund_cents(item: str, grade: str) -> int:
    """Deposit share refunded for a returned item's grade."""
    deposit = deposit_cents(item)
    if grade == "wearable":
        return deposit
    if grade == "worn":
        return deposit // 2
    if grade == "damaged":
        return 0
    raise ValidationError(f"unknown return grade {grade!r}")


def _stock_row(store: Store, item: str, size: str) -> Record | None:
    return store.find("uniform_stock", item=item, size=size)


def _validate_stock(_store: Store, values: Record) -> None:
    if int(values["on_hand"]) < 0:
        raise ValidationError("on_hand must not be negative")


def _validate_issue(store: Store, values: Record) -> None:
    if not creating(values):
        return
    stock = _stock_row(store, str(values["item"]), str(values["size"]))
    if stock is None or int(stock["on_hand"]) < 1:
        raise ConflictError(f"no {values['size']} {values['item']} in stock")
    expected = deposit_cents(str(values["item"]))
    if int(values["deposit_cents"]) != expected:
        raise ValidationError(f"deposit_cents must be the computed {expected}")


def _validate_return(store: Store, values: Record) -> None:
    if not creating(values):
        return
    issue = store.get("uniform_issues", int(values["issue_id"]))
    if issue["status"] != "issued":
        raise ConflictError(f"issue #{issue['id']} is {issue['status']}")
    if parse_ts(str(values["returned_at"])) < parse_ts(str(issue["issued_at"])):
        raise ValidationError("returned_at cannot precede issued_at")
    expected = refund_cents(str(issue["item"]), str(values["grade"]))
    if int(values["refund_cents"]) != expected:
        raise ValidationError(f"refund_cents must be the grade-computed {expected}")


STOCK_SPEC = spec(
    "uniform_stock",
    item=text(choices=ITEMS),
    size=text(choices=SIZES),
    on_hand=count(minimum=0, maximum=1_000),
    reorder_at=count(minimum=0, maximum=100, default=2),
    status=status("active", ("active", "discontinued")),
    transitions={"active": ("discontinued",)},
    validate=_validate_stock,
)

ISSUE_SPEC = spec(
    "uniform_issues",
    staff_name=text(),
    item=text(choices=ITEMS),
    size=text(choices=SIZES),
    issued_at=stamp(),
    deposit_cents=money(default=0),
    status=status("issued", ("issued", "returned", "written_off")),
    transitions={"issued": ("returned", "written_off")},
    validate=_validate_issue,
)

RETURN_SPEC = spec(
    "uniform_returns",
    issue_id=ref(),
    returned_at=stamp(),
    grade=text(choices=GRADES),
    refund_cents=money(default=0),
    received_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_return,
)

SPECS = {s.table: s for s in (STOCK_SPEC, ISSUE_SPEC, RETURN_SPEC)}


# -- service layer ---------------------------------------------------
def issue_uniform(store: Store, staff_name: str, item: str, size: str, issued_at: str) -> Record:
    """Issue one item; stock falls and deposit is computed together."""
    parse_ts(issued_at, "issued_at")
    with store.transaction():
        stock = _stock_row(store, item, size)
        if stock is None:
            raise ConflictError(f"no stock row for {size} {item}")
        issue = store.create(
            "uniform_issues",
            {
                "staff_name": staff_name,
                "item": item,
                "size": size,
                "issued_at": issued_at,
                "deposit_cents": deposit_cents(item),
            },
        )
        store.update("uniform_stock", int(stock["id"]), {"on_hand": int(stock["on_hand"]) - 1})
    issue["replacement_cents"] = REPLACEMENT_CENTS[item]
    return issue


def return_uniform(
    store: Store, issue_id: int, returned_at: str, grade: str, received_by: str
) -> Record:
    """Return one item; wearable stock rises, refund is graded."""
    parse_ts(returned_at, "returned_at")
    issue = store.get("uniform_issues", issue_id)
    refund = refund_cents(str(issue["item"]), grade)
    with store.transaction():
        row = store.create(
            "uniform_returns",
            {
                "issue_id": issue_id,
                "returned_at": returned_at,
                "grade": grade,
                "refund_cents": refund,
                "received_by": received_by,
            },
        )
        store.transition("uniform_issues", issue_id, "returned")
        if grade == "wearable":
            stock = _stock_row(store, str(issue["item"]), str(issue["size"]))
            if stock is not None:
                store.update(
                    "uniform_stock",
                    int(stock["id"]),
                    {"on_hand": int(stock["on_hand"]) + 1},
                )
    row["deposit_cents"] = issue["deposit_cents"]
    row["shortfall_cents"] = int(issue["deposit_cents"]) - refund
    return row


def staff_position(store: Store, staff_name: str) -> Record:
    """Items held and deposits outstanding for one staff member."""
    issues = store.list("uniform_issues", where={"staff_name": staff_name})
    held = [row for row in issues if row["status"] == "issued"]
    return {
        "staff_name": staff_name,
        "items_held": len(held),
        "held": [f"{row['size']} {row['item']}" for row in held],
        "deposits_held_cents": commands.total_cents(held, "deposit_cents"),
        "issues_total": len(issues),
    }


def uniforms_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, returns, and low stock over a window (manager)."""
    issues = store.list_between("uniform_issues", "issued_at", format_ts(start), format_ts(end))
    returns = store.list_between(
        "uniform_returns",
        "returned_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    low = [
        row
        for row in store.list("uniform_stock", where={"status": "active"})
        if int(row["on_hand"]) <= int(row["reorder_at"])
    ]
    return {
        "issues": len(issues),
        "by_item": commands.counts_by(issues, "item", ITEMS),
        "deposits_taken_cents": commands.total_cents(issues, "deposit_cents"),
        "returns": len(returns),
        "refunds_cents": commands.total_cents(returns, "refund_cents"),
        "low_stock_lines": len(low),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    items=ITEMS,
    sizes=SIZES,
    replacement_cents=REPLACEMENT_CENTS,
    grades=GRADES,
)
list_stock = commands.lister("uniform_stock", order="item", filters=("item", "size", "status"))
add_stock = commands.creator("uniform_stock", ("item", "size", "on_hand", "reorder_at"))
list_issues = commands.lister(
    "uniform_issues", order="issued_at", filters=("staff_name", "item", "status")
)
list_returns = commands.lister(
    "uniform_returns", order="returned_at", filters=("grade",), int_filters=("issue_id",)
)


@commands.options("staff_name", "item", "size", "issued_at")
def issue(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue a uniform item against stock (manager)."""
    return issue_uniform(
        ctx.store,
        commands.require(args, "staff_name"),
        commands.require(args, "item"),
        commands.require(args, "size"),
        commands.require(args, "issued_at"),
    )


@commands.options("issue_id", "returned_at", "grade")
def return_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """Return a uniform item with a grade (manager)."""
    return return_uniform(
        ctx.store,
        commands.require_int(args, "issue_id"),
        commands.require(args, "returned_at"),
        commands.require(args, "grade"),
        ctx.actor.name,
    )


@commands.options("staff_name")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Uniform position for one staff member (manager)."""
    return staff_position(ctx.store, commands.require(args, "staff_name"))


@commands.options("item", "grade")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.require(args, "item")
    grade = args.get("grade", "wearable")
    return {
        "item": item,
        "replacement_cents": REPLACEMENT_CENTS.get(item),
        "deposit_cents": deposit_cents(item),
        "refund_cents": refund_cents(item, grade),
        "grade": grade,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Uniform summary over a window (manager)."""
    start, end = commands.date_window(args)
    return uniforms_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "uniforms",
    ("catalogue", "Items, sizes, replacement costs.", catalogue),
    ("quote", "Deposit and refund for an item.", quote),
    ("stock", "Stock by item and size (manager).", list_stock),
    ("stock-add", "Add a stock line (manager).", add_stock),
    ("issue", "Issue a uniform item (manager).", issue),
    ("issues", "Issue register (manager).", list_issues),
    ("return", "Return a uniform item (manager).", return_cmd),
    ("returns", "Return register (manager).", list_returns),
    ("position", "Staff uniform position (manager).", position),
    ("summary", "Uniform summary over a window (manager).", summary),
)
