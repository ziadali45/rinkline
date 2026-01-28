"""Bursaries: hardship help with fees, kit, and travel.

Rules unique to this slice:
- Help is means-tested on household income in exact cents a year.
  At or under 2,500,000 cents the fund may cover the whole cost;
  the covered share falls by income band to a quarter at
  4,500,000 cents, and above that there is no bursary, however
  sympathetic the case — the band table is the policy.
- An award never exceeds the stated cost, and the covered amount
  is computed from the band, not typed: an award row whose amount
  disagrees with its band arithmetic is refused.
- Awards pay out in monthly instalments that sum exactly to the
  award; the remainder cents ride on the first instalment, so
  10,001 cents over three months is 3,335 + 3,333 + 3,333.
- One live application per skater per season; a refused applicant
  may reapply next season, not next week.
- Income, names, and awards are sensitive: manager-only, and the
  decision itself needs a manager who is not the applicant's coach
  as recorded on the application.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.bursaries_domain import APPLICATION_SPEC as APPLICATION_SPEC
from rinkline.bursaries_domain import AWARD_SPEC as AWARD_SPEC
from rinkline.bursaries_domain import BANDS as BANDS
from rinkline.bursaries_domain import MAX_INSTALMENTS as MAX_INSTALMENTS
from rinkline.bursaries_domain import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.bursaries_domain import PURPOSES as PURPOSES
from rinkline.bursaries_domain import SPECS as SPECS
from rinkline.bursaries_domain import _application as _application
from rinkline.bursaries_domain import _validate_application as _validate_application
from rinkline.bursaries_domain import _validate_award as _validate_award
from rinkline.bursaries_domain import _validate_payment as _validate_payment
from rinkline.bursaries_domain import award_cents as award_cents
from rinkline.bursaries_domain import covered_bps as covered_bps
from rinkline.bursaries_domain import instalment_plan as instalment_plan
from rinkline.dates import format_ts, parse_ts
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def decide(
    store: Store, application_id: int, decided_at: str, decided_by: str, instalments: int
) -> Record:
    """Award the band-computed amount and close the application."""
    parse_ts(decided_at, "decided_at")
    application = _application(store, application_id)
    amount = award_cents(int(application["cost_cents"]), int(application["household_income_cents"]))
    with store.transaction():
        award = store.create(
            "bursary_awards",
            {
                "application_id": application_id,
                "decided_at": decided_at,
                "decided_by": decided_by,
                "amount_cents": amount,
                "instalments": instalments,
            },
        )
        store.transition("bursary_applications", application_id, "awarded")
    award["plan_cents"] = instalment_plan(amount, instalments)
    award["covered_bps"] = covered_bps(int(application["household_income_cents"]))
    return award


def award_position(store: Store, award_id: int) -> Record:
    """Instalments paid and remaining on one award."""
    award = store.get("bursary_awards", award_id)
    plan = instalment_plan(int(award["amount_cents"]), int(award["instalments"]))
    paid = [
        row
        for row in store.list("bursary_payments", where={"award_id": award_id})
        if row["status"] == "paid"
    ]
    paid_total = commands.total_cents(paid, "amount_cents")
    return {
        "award_id": award_id,
        "status": award["status"],
        "amount_cents": award["amount_cents"],
        "plan_cents": plan,
        "instalments_paid": len(paid),
        "paid_cents": paid_total,
        "remaining_cents": int(award["amount_cents"]) - paid_total,
    }


def bursaries_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Applications, awards, and spend over a window (manager)."""
    applications = store.list_between(
        "bursary_applications", "applied_at", format_ts(start), format_ts(end)
    )
    awards = store.list_between("bursary_awards", "decided_at", format_ts(start), format_ts(end))
    payments = store.list_between(
        "bursary_payments",
        "paid_at",
        format_ts(start),
        format_ts(end),
        where={"status": "paid"},
    )
    return {
        "applications": len(applications),
        "by_purpose": commands.counts_by(applications, "purpose", PURPOSES),
        "awards": len(awards),
        "awarded_cents": commands.total_cents(awards, "amount_cents"),
        "paid_cents": commands.total_cents(payments, "amount_cents"),
        "pending": commands.count_where(applications, "status", "pending"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    purposes=PURPOSES,
    bands=[{"income_ceiling_cents": c, "covered_bps": b} for c, b in BANDS],
    max_instalments=MAX_INSTALMENTS,
)
list_applications = commands.lister(
    "bursary_applications", order="applied_at", filters=("status", "season", "purpose")
)
apply = commands.creator(
    "bursary_applications",
    (
        "skater_name",
        "season",
        "purpose",
        "cost_cents",
        "household_income_cents",
        "coach_name",
        "applied_at",
    ),
)
refuse = commands.dated_transitioner("bursary_applications", "refused")
list_awards = commands.lister("bursary_awards", order="decided_at", filters=("status",))
list_payments = commands.lister("bursary_payments", order="paid_at", int_filters=("award_id",))
pay_instalment = commands.creator(
    "bursary_payments", ("award_id", "instalment_number", "paid_at", "amount_cents")
)


@commands.options("cost_cents", "household_income_cents")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    cost = commands.require_int(args, "cost_cents")
    income = commands.require_int(args, "household_income_cents")
    return {
        "cost_cents": cost,
        "household_income_cents": income,
        "covered_bps": covered_bps(income),
        "award_cents": award_cents(cost, income),
        "family_pays_cents": cost - award_cents(cost, income),
    }


@commands.options("application_id", "decided_at", "instalments")
def award(ctx: commands.Context, args: commands.Args) -> Record:
    """Decide an application at the band amount (manager)."""
    return decide(
        ctx.store,
        commands.require_int(args, "application_id"),
        commands.require(args, "decided_at"),
        ctx.actor.name,
        commands.require_int(args, "instalments"),
    )


@commands.options("award_id")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Instalment position on one award (manager)."""
    return award_position(ctx.store, commands.require_int(args, "award_id"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Bursary summary over a window (manager)."""
    start, end = commands.date_window(args)
    return bursaries_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "bursaries",
    ("catalogue", "Income bands and covered shares.", catalogue),
    ("quote", "Award for a cost at a household income.", quote),
    ("apply", "Record a bursary application (manager).", apply),
    ("applications", "Application register (manager).", list_applications),
    ("refuse", "Refuse an application (manager).", refuse),
    ("award", "Award at the band amount (manager).", award),
    ("awards", "Award register (manager).", list_awards),
    ("position", "Instalment position (manager).", position),
    ("pay", "Pay one instalment exactly (manager).", pay_instalment),
    ("payments", "Instalment register (manager).", list_payments),
    ("summary", "Bursary summary over a window (manager).", summary),
)
