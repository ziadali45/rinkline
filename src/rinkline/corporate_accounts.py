"""Corporate accounts: companies buying on terms, aged honestly.

Rules unique to this slice:
- Credit is a hard ceiling. An invoice that would take the
  account's outstanding balance past its credit limit is refused
  in the same transaction that would have created it; there is no
  over-limit state for a manager to discover at month end.
- Due dates are computed from the account's terms in whole days
  at issue time and pinned on the invoice, so renegotiating terms
  later does not move invoices already sent.
- Payments settle one invoice at a time and cannot pass its
  balance. Part-payment is a status the invoice earns from the
  arithmetic, not a label someone types.
- Ageing is computed against an explicit date into exact buckets
  of days past due, so the board pack for a given date never
  changes under the reader.
- Suspended accounts take no new invoices but can still be paid,
  because stopping money in helps nobody.
- Nothing here is viewer-safe beyond the terms catalogue: account
  names, balances, and ageing need a manager; taking a payment
  needs an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text
from rinkline.store_spec import specs_of

TERMS_DAYS = (7, 14, 30, 45, 60)
PAYMENT_METHODS = ("transfer", "card", "cheque")
AGEING_BUCKETS = ((0, "current"), (30, "1_30"), (60, "31_60"), (90, "61_90"), (10**9, "over_90"))


def ageing_bucket(days_past_due: int) -> str:
    """Bucket name for an exact days-past-due count."""
    if days_past_due <= 0:
        return "current"
    for ceiling, name in AGEING_BUCKETS[1:]:
        if days_past_due <= ceiling:
            return name
    return "over_90"


def outstanding_cents(store: Store, account_id: int) -> int:
    """Open invoice balances for one account, exact cents in SQL."""
    where = {"account_id": account_id, "status": ("open", "part_paid")}
    invoiced = store.sum_field("corporate_invoices", "amount_cents", where)
    paid = store.sum_field("corporate_invoices", "paid_cents", where)
    return invoiced - paid


def _validate_account(_store: Store, values: Record) -> None:
    if int(values["terms_days"]) not in TERMS_DAYS:
        raise ValidationError(f"terms_days must be one of {TERMS_DAYS}")


def _validate_invoice(store: Store, values: Record) -> None:
    account = store.get("corporate_accounts", int(values["account_id"]))
    if int(values["paid_cents"]) > int(values["amount_cents"]):
        raise ValidationError("paid_cents exceeds the invoice amount")
    if parse_ts(str(values["due_at"])) < parse_ts(str(values["issued_at"])):
        raise ValidationError("due_at is before issued_at")
    if "id" not in values:
        if account["status"] != "active":
            raise ConflictError(f"account {account['company_name']} is {account['status']}")
        projected = outstanding_cents(store, int(values["account_id"])) + int(
            values["amount_cents"]
        )
        if projected > int(account["credit_limit_cents"]):
            raise ValidationError(
                f"invoice takes outstanding to {projected}, past the "
                f"{account['credit_limit_cents']} credit limit"
            )


def _validate_payment(store: Store, values: Record) -> None:
    invoice = store.get("corporate_invoices", int(values["invoice_id"]))
    if invoice["status"] == "void" and "id" not in values:
        raise ConflictError(f"invoice #{invoice['id']} is void")
    if "id" not in values:
        balance = int(invoice["amount_cents"]) - int(invoice["paid_cents"])
        if int(values["amount_cents"]) > balance:
            raise ValidationError(f"payment exceeds the {balance} cents invoice balance")


ACCOUNT_SPEC = Spec(
    table="corporate_accounts",
    fields=(
        text("company_name", max_length=80),
        email("contact_email"),
        money("credit_limit_cents", maximum=100_000_000),
        count("terms_days", minimum=1, maximum=90),
        status("active", ("active", "suspended", "closed")),
    ),
    unique=("company_name",),
    transitions={"active": ("suspended", "closed"), "suspended": ("active", "closed")},
    validate=_validate_account,
)

INVOICE_SPEC = Spec(
    table="corporate_invoices",
    fields=(
        ref("account_id"),
        stamp("issued_at"),
        stamp("due_at"),
        money("amount_cents"),
        money("paid_cents", default=0),
        text("description", max_length=120),
        status("open", ("open", "part_paid", "paid", "void")),
    ),
    transitions={"open": ("part_paid", "paid", "void"), "part_paid": ("paid", "void")},
    validate=_validate_invoice,
)

PAYMENT_SPEC = Spec(
    table="corporate_payments",
    fields=(
        ref("invoice_id"),
        stamp("paid_at"),
        money("amount_cents"),
        text("method", choices=PAYMENT_METHODS),
        text("reference", max_length=40),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_payment,
)

SPECS = specs_of(ACCOUNT_SPEC, INVOICE_SPEC, PAYMENT_SPEC)


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Terms options and ageing buckets; viewer-safe."""
    return {
        "terms_days": list(TERMS_DAYS),
        "payment_methods": list(PAYMENT_METHODS),
        "ageing_buckets": [name for _ceiling, name in AGEING_BUCKETS],
    }


add_account = commands.creator(
    "corporate_accounts", ("company_name", "contact_email", "credit_limit_cents", "terms_days")
)
list_accounts = commands.lister("corporate_accounts", order="company_name", filters=("status",))
list_invoices = commands.lister("corporate_invoices", order="due_at", filters=("status",))


@commands.options("account_id", "issued_at", "amount_cents", "description")
def invoice(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue an invoice inside the credit limit (manager)."""
    account = ctx.store.get("corporate_accounts", commands.require_int(args, "account_id"))
    issued = commands.require_date(args, "issued_at")
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    due = issued + timedelta(days=int(account["terms_days"]))
    return ctx.store.create(
        "corporate_invoices",
        {
            "account_id": account["id"],
            "issued_at": args["issued_at"],
            "due_at": format_ts(due),
            "amount_cents": amount,
            "description": commands.require(args, "description"),
        },
    )


@commands.options("invoice_id", "paid_at", "amount_cents", "method", "reference")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    """Pay one invoice, part or in full, capped at its balance."""
    entry = ctx.store.get("corporate_invoices", commands.require_int(args, "invoice_id"))
    amount = commands.require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    commands.require_date(args, "paid_at")
    with ctx.store.transaction():
        payment = ctx.store.create(
            "corporate_payments",
            {
                "invoice_id": entry["id"],
                "paid_at": args["paid_at"],
                "amount_cents": amount,
                "method": commands.require(args, "method"),
                "reference": commands.require(args, "reference"),
            },
        )
        paid = int(entry["paid_cents"]) + amount
        target = "paid" if paid == int(entry["amount_cents"]) else "part_paid"
        if target == entry["status"]:
            ctx.store.update("corporate_invoices", int(entry["id"]), {"paid_cents": paid})
        else:
            ctx.store.transition(
                "corporate_invoices", int(entry["id"]), target, {"paid_cents": paid}
            )
    payment["invoice_status"] = target
    payment["invoice_balance_cents"] = int(entry["amount_cents"]) - paid
    return payment


@commands.options("id", "at")
def void_invoice(ctx: commands.Context, args: commands.Args) -> Record:
    """Void an unpaid invoice at an explicit date (manager)."""
    entry = commands.get_guarded(
        ctx, "corporate_invoices", args, ("open",), "invoice #{id} is {status}"
    )
    commands.require_date(args, "at")
    if int(entry["paid_cents"]) > 0:
        raise ConflictError("an invoice with payments cannot be voided")
    return ctx.store.transition("corporate_invoices", int(entry["id"]), "void")


@commands.options("account_id", "at")
def account_position(ctx: commands.Context, args: commands.Args) -> Record:
    """One account's outstanding, headroom, and overdue count."""
    account = ctx.store.get("corporate_accounts", commands.require_int(args, "account_id"))
    at = commands.require_date(args, "at")
    invoices = ctx.store.list(
        "corporate_invoices",
        where={"account_id": account["id"], "status": ("open", "part_paid")},
    )
    outstanding = outstanding_cents(ctx.store, int(account["id"]))
    return {
        "company_name": account["company_name"],
        "status": account["status"],
        "credit_limit_cents": account["credit_limit_cents"],
        "outstanding_cents": outstanding,
        "headroom_cents": int(account["credit_limit_cents"]) - outstanding,
        "open_invoices": len(invoices),
        "overdue_invoices": sum(1 for row in invoices if parse_ts(str(row["due_at"])) < at),
    }


@commands.options("at")
def ageing(ctx: commands.Context, args: commands.Args) -> Record:
    """Outstanding balances by days-past-due bucket (manager)."""
    at = commands.require_date(args, "at")
    buckets: dict[str, Record] = {
        name: {"invoices": 0, "balance_cents": 0} for _ceiling, name in AGEING_BUCKETS
    }
    for row in ctx.store.list("corporate_invoices", where={"status": ("open", "part_paid")}):
        days = (at - parse_ts(str(row["due_at"]))).days
        bucket = buckets[ageing_bucket(days)]
        bucket["invoices"] += 1
        bucket["balance_cents"] += int(row["amount_cents"]) - int(row["paid_cents"])
    return {"at": args["at"], "buckets": buckets}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Invoiced and collected over a window, aggregated in SQL."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    open_where = {"status": ("open", "part_paid")}
    outstanding = ctx.store.sum_field(
        "corporate_invoices", "amount_cents", open_where
    ) - ctx.store.sum_field("corporate_invoices", "paid_cents", open_where)
    return {
        "accounts": ctx.store.count("corporate_accounts"),
        "active_accounts": ctx.store.count("corporate_accounts", {"status": "active"}),
        "invoiced_cents": window.total(
            "corporate_invoices",
            "amount_cents",
            "issued_at",
            status=("open", "part_paid", "paid"),
        ),
        "collected_cents": window.total(
            "corporate_payments", "amount_cents", "paid_at", status="recorded"
        ),
        "total_outstanding_cents": outstanding,
    }


COMMANDS = (
    commands.cmd("corporate catalogue", "Terms and ageing buckets.", catalogue),
    commands.cmd("corporate account-add", "Add a company account (manager).", add_account),
    commands.cmd("corporate accounts", "List accounts (manager).", list_accounts),
    commands.cmd("corporate invoice", "Issue an invoice (manager).", invoice),
    commands.cmd("corporate invoices", "List invoices (manager).", list_invoices),
    commands.cmd("corporate pay", "Pay one invoice.", pay),
    commands.cmd("corporate void", "Void an unpaid invoice (manager).", void_invoice),
    commands.cmd("corporate position", "Account position (manager).", account_position),
    commands.cmd("corporate ageing", "Ageing buckets (manager).", ageing),
    commands.cmd("corporate summary", "Corporate summary (manager).", summary),
)
