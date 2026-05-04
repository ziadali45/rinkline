"""Cash handling: tills counted by denomination, deposits reconciled.

Rules unique to this slice:
- A count is a denomination breakdown, not a typed total. The
  counted amount is computed from note and coin counts in exact
  cents, so a transposed total cannot hide inside a plausible one.
- Variance is counted minus expected, signed. A variance beyond
  five hundred cents either way opens an investigation flag on the
  count itself; small variances are recorded plainly, because
  hiding either kind is how tills quietly bleed.
- The float stays in the till. A deposit may take at most the
  latest counted cash above the float, is sealed in a uniquely
  referenced bag, and moves prepared, banked, reconciled. The bank
  statement amount is recorded at reconciliation and any shortfall
  against the bag amount stays visible as its own number.
- Counts are stamped with the authenticated actor, never a typed
  name, so who counted is not a matter of handwriting.
- The denomination catalogue is viewer-safe. Counting needs an
  operator; tills, deposits, reconciliation, and the variance
  summary need a manager because they move and judge money.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text
from rinkline.store_spec import specs_of

DENOMINATIONS = (
    ("notes_100", 10_000),
    ("notes_50", 5_000),
    ("notes_20", 2_000),
    ("notes_10", 1_000),
    ("notes_5", 500),
    ("coins_100", 100),
    ("coins_50", 50),
    ("coins_20", 20),
    ("coins_10", 10),
    ("coins_5", 5),
    ("coins_1", 1),
)
INVESTIGATE_OVER_CENTS = 500


def counted_total_cents(breakdown: Record) -> int:
    """Exact counted cash from a denomination breakdown."""
    total = 0
    for name, value in DENOMINATIONS:
        pieces = int(breakdown.get(name, 0))
        if pieces < 0:
            raise ValidationError(f"{name} must not be negative")
        total += pieces * value
    return total


def variance_flag(variance_cents: int) -> str:
    """Investigation flag for a signed variance, threshold inclusive."""
    if abs(variance_cents) > INVESTIGATE_OVER_CENTS:
        return "investigate"
    return "clear" if variance_cents == 0 else "noted"


def _validate_till(_store: Store, values: Record) -> None:
    if int(values["float_cents"]) < 0:
        raise ValidationError("float_cents must not be negative")


def _validate_count(store: Store, values: Record) -> None:
    till = store.get("cash_tills", int(values["till_id"]))
    if till["status"] != "in_service" and "id" not in values:
        raise ConflictError(f"till {till['name']} is {till['status']}")
    computed = counted_total_cents(values)
    if int(values["counted_cents"]) != computed:
        raise ValidationError(f"counted_cents must equal the breakdown total {computed}")
    if int(values["variance_cents"]) != computed - int(values["expected_cents"]):
        raise ValidationError("variance_cents must be counted minus expected")


def latest_count(store: Store, till_id: int) -> Record | None:
    return store.latest("cash_counts", where={"till_id": till_id}, order="counted_at")


def _validate_deposit(store: Store, values: Record) -> None:
    till = store.get("cash_tills", int(values["till_id"]))
    if "id" not in values:
        last = latest_count(store, int(values["till_id"]))
        if last is None:
            raise ConflictError(f"till {till['name']} has never been counted")
        available = int(last["counted_cents"]) - int(till["float_cents"])
        if int(values["amount_cents"]) > available:
            raise ValidationError(f"deposit exceeds counted cash above float ({available} cents)")
    if values["status"] == "reconciled" and values.get("statement_cents") is None:
        raise ValidationError("reconciled deposits need statement_cents")


TILL_SPEC = Spec(
    table="cash_tills",
    fields=(
        text("name", max_length=40),
        text("location", max_length=60),
        money("float_cents"),
        status("in_service", ("in_service", "out_of_service", "retired")),
    ),
    unique=("name",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_till,
)

COUNT_SPEC = Spec(
    table="cash_counts",
    fields=(
        ref("till_id"),
        stamp("counted_at"),
        text("counted_by", max_length=60),
        money("expected_cents"),
        money("counted_cents"),
        count("variance_cents", minimum=-10_000_000, maximum=10_000_000),
        text("flag", choices=("clear", "noted", "investigate")),
        *(count(name, maximum=100_000, default=0) for name, _value in DENOMINATIONS),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_count,
)

DEPOSIT_SPEC = Spec(
    table="bank_deposits",
    fields=(
        ref("till_id"),
        stamp("prepared_at"),
        money("amount_cents"),
        text("bag_reference", max_length=30),
        stamp("banked_at", required=False),
        money("statement_cents", required=False),
        status("prepared", ("prepared", "banked", "reconciled", "disputed")),
    ),
    unique=("bag_reference",),
    transitions={
        "prepared": ("banked", "disputed"),
        "banked": ("reconciled", "disputed"),
        "disputed": ("reconciled",),
    },
    validate=_validate_deposit,
)

SPECS = specs_of(TILL_SPEC, COUNT_SPEC, DEPOSIT_SPEC)


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Denominations and the investigation threshold; viewer-safe."""
    return {
        "denominations": [{"field": name, "value_cents": value} for name, value in DENOMINATIONS],
        "investigate_over_cents": INVESTIGATE_OVER_CENTS,
    }


add_till = commands.creator("cash_tills", ("name", "location", "float_cents"))
list_tills = commands.lister("cash_tills", order="name", filters=("status",))
list_counts = commands.lister("cash_counts", order="counted_at", filters=("flag", "status"))
list_deposits = commands.lister("bank_deposits", order="prepared_at", filters=("status",))


@commands.options("till_id", "counted_at", "expected_cents", *(name for name, _v in DENOMINATIONS))
def count_till(ctx: commands.Context, args: commands.Args) -> Record:
    """Count a till by denomination; the actor is stamped, not typed."""
    breakdown: Record = {
        name: commands.optional_int(args, name, 0) for name, _value in DENOMINATIONS
    }
    counted = counted_total_cents(breakdown)
    expected = commands.require_int(args, "expected_cents")
    if expected < 0:
        raise ValidationError("expected_cents must not be negative")
    commands.require_date(args, "counted_at")
    variance = counted - expected
    return ctx.store.create(
        "cash_counts",
        {
            "till_id": commands.require_int(args, "till_id"),
            "counted_at": args["counted_at"],
            "counted_by": ctx.actor.name,
            "expected_cents": expected,
            "counted_cents": counted,
            "variance_cents": variance,
            "flag": variance_flag(variance),
            **breakdown,
        },
    )


@commands.options("till_id", "prepared_at", "amount_cents", "bag_reference")
def prepare_deposit(ctx: commands.Context, args: commands.Args) -> Record:
    """Seal a deposit bag from counted cash above the float."""
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "prepared_at")
    return ctx.store.create(
        "bank_deposits",
        {
            "till_id": commands.require_int(args, "till_id"),
            "prepared_at": args["prepared_at"],
            "amount_cents": amount,
            "bag_reference": commands.require(args, "bag_reference"),
        },
    )


@commands.options("id", "at")
def bank_deposit(ctx: commands.Context, args: commands.Args) -> Record:
    """Mark a prepared bag banked at an explicit date (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition(
        "bank_deposits", commands.require_int(args, "id"), "banked", {"banked_at": args["at"]}
    )


@commands.options("id", "statement_cents")
def reconcile(ctx: commands.Context, args: commands.Args) -> Record:
    """Reconcile a banked bag against the statement amount."""
    entry = commands.get_guarded(
        ctx, "bank_deposits", args, ("banked", "disputed"), "deposit #{id} is {status}"
    )
    statement = commands.require_int(args, "statement_cents")
    if statement < 0:
        raise ValidationError("statement_cents must not be negative")
    done = ctx.store.transition(
        "bank_deposits", int(entry["id"]), "reconciled", {"statement_cents": statement}
    )
    done["shortfall_cents"] = int(entry["amount_cents"]) - statement
    return done


@commands.options("till_id")
def till_position(ctx: commands.Context, args: commands.Args) -> Record:
    """One till's float, latest count, and undeposited cash."""
    till = ctx.store.get("cash_tills", commands.require_int(args, "till_id"))
    last = latest_count(ctx.store, int(till["id"]))
    deposits = ctx.store.list("bank_deposits", where={"till_id": till["id"]})
    in_transit = sum(
        int(row["amount_cents"]) for row in deposits if row["status"] in ("prepared", "banked")
    )
    counted = int(last["counted_cents"]) if last else 0
    return {
        "till": till["name"],
        "status": till["status"],
        "float_cents": till["float_cents"],
        "last_counted_at": last["counted_at"] if last else None,
        "last_counted_cents": counted if last else None,
        "last_variance_cents": last["variance_cents"] if last else None,
        "deposits_in_transit_cents": in_transit,
        "available_to_deposit_cents": max(counted - int(till["float_cents"]), 0) if last else 0,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Variance and deposit picture over a window (manager)."""
    counts = [
        row
        for row in commands.window_rows(ctx.store, "cash_counts", "counted_at", args)
        if row["status"] == "recorded"
    ]
    deposits = commands.window_rows(ctx.store, "bank_deposits", "prepared_at", args)
    return {
        "counts": len(counts),
        "net_variance_cents": sum(int(row["variance_cents"]) for row in counts),
        "investigations": sum(1 for row in counts if row["flag"] == "investigate"),
        "deposits_prepared": len(deposits),
        "deposited_cents": sum(int(row["amount_cents"]) for row in deposits),
        "unreconciled": sum(1 for row in deposits if row["status"] in ("prepared", "banked")),
        "statement_shortfall_cents": sum(
            int(row["amount_cents"]) - int(row["statement_cents"])
            for row in deposits
            if row["status"] == "reconciled" and row["statement_cents"] is not None
        ),
    }


COMMANDS = (
    commands.cmd("cash catalogue", "Denominations and thresholds.", catalogue),
    commands.cmd("cash till-add", "Add a till (manager).", add_till),
    commands.cmd("cash tills", "List tills (manager).", list_tills),
    commands.cmd("cash count", "Count a till by denomination.", count_till),
    commands.cmd("cash counts", "List counts (manager).", list_counts),
    commands.cmd("cash deposit", "Prepare a deposit bag (manager).", prepare_deposit),
    commands.cmd("cash deposits", "List deposits (manager).", list_deposits),
    commands.cmd("cash bank", "Mark a bag banked (manager).", bank_deposit),
    commands.cmd("cash reconcile", "Reconcile to statement (manager).", reconcile),
    commands.cmd("cash position", "Till cash position (manager).", till_position),
    commands.cmd("cash summary", "Variance summary (manager).", summary),
)
