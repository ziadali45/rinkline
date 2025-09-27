"""Tool library: tools, members, loans, reservations, and fines.

Rules unique to this slice:
- Loan length runs by category, the deposit is a quarter of the
  replacement cost floored at five pounds, and both are pinned
  on the loan row in the borrowing transaction.
- A member holds at most five tools and twenty kilograms at
  once, and the deposit balance must cover every deposit held;
  all three are summed live before a loan is written.
- Overdue fines run per started late day, capped at half the
  replacement cost, and a payment cannot pass the outstanding
  fine it settles.
- Renewals stop at two, never run past a reservation another
  member holds, and an overdue loan cannot renew at all.
- Member names, deposits, and fines are sensitive: registers,
  positions, and the summary need a manager. Returns and
  maintenance records are operator work; catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.tool_library_services import DEPOSIT_BASIS_POINTS as DEPOSIT_BASIS_POINTS
from rinkline.tool_library_services import LOAN_DAYS as LOAN_DAYS
from rinkline.tool_library_services import LOAN_SPEC as LOAN_SPEC
from rinkline.tool_library_services import LOAN_STATUSES as LOAN_STATUSES
from rinkline.tool_library_services import MAINTENANCE_KINDS as MAINTENANCE_KINDS
from rinkline.tool_library_services import MAINTENANCE_SPEC as MAINTENANCE_SPEC
from rinkline.tool_library_services import MAX_CARRY_GRAMS as MAX_CARRY_GRAMS
from rinkline.tool_library_services import MAX_CONCURRENT_LOANS as MAX_CONCURRENT_LOANS
from rinkline.tool_library_services import MAX_RENEWALS as MAX_RENEWALS
from rinkline.tool_library_services import MEMBER_SPEC as MEMBER_SPEC
from rinkline.tool_library_services import MEMBER_STATUSES as MEMBER_STATUSES
from rinkline.tool_library_services import MIN_DEPOSIT_CENTS as MIN_DEPOSIT_CENTS
from rinkline.tool_library_services import PAYMENT_METHODS as PAYMENT_METHODS
from rinkline.tool_library_services import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.tool_library_services import RESERVATION_SPEC as RESERVATION_SPEC
from rinkline.tool_library_services import RESERVATION_STATUSES as RESERVATION_STATUSES
from rinkline.tool_library_services import SPECS as SPECS
from rinkline.tool_library_services import TOOL_CATEGORIES as TOOL_CATEGORIES
from rinkline.tool_library_services import TOOL_SPEC as TOOL_SPEC
from rinkline.tool_library_services import TOOL_STATUSES as TOOL_STATUSES
from rinkline.tool_library_services import borrow_tool as borrow_tool
from rinkline.tool_library_services import deposit_cents as deposit_cents
from rinkline.tool_library_services import due_at as due_at
from rinkline.tool_library_services import grams_from_kg as grams_from_kg
from rinkline.tool_library_services import late_days as late_days
from rinkline.tool_library_services import loan_days as loan_days
from rinkline.tool_library_services import member_position as member_position
from rinkline.tool_library_services import overdue_fine_cents as overdue_fine_cents
from rinkline.tool_library_services import overdue_loans as overdue_loans
from rinkline.tool_library_services import pay_fine as pay_fine
from rinkline.tool_library_services import quote_loan as quote_loan
from rinkline.tool_library_services import record_maintenance as record_maintenance
from rinkline.tool_library_services import renew_loan as renew_loan
from rinkline.tool_library_services import renewed_due_at as renewed_due_at
from rinkline.tool_library_services import reserve_tool as reserve_tool
from rinkline.tool_library_services import return_tool as return_tool
from rinkline.tool_library_services import tool_library_summary as tool_library_summary

# -- CLI layer -------------------------------------------------------
toollib_catalogue = commands.catalogue_of(
    tool_categories=TOOL_CATEGORIES,
    max_concurrent_loans=MAX_CONCURRENT_LOANS,
    max_carry_grams=MAX_CARRY_GRAMS,
    max_renewals=MAX_RENEWALS,
)
toollib_quote = commands.calculator(
    quote_loan, "replacement_cents:int", "category", "borrowed_at:datestr", "daily_fine_cents:int"
)
toollib_tools = commands.lister("library_tools", order="code", filters=("category", "status"))
toollib_tool_add = commands.creator(
    "library_tools",
    ("code", "name", "category", "replacement_cents", "daily_fine_cents", "weight_grams"),
)
toollib_members = commands.lister("tool_members", order="name", filters=("status",))
toollib_member_add = commands.creator(
    "tool_members", ("name", "email", "joined_at", "deposit_balance_cents")
)
toollib_borrow = commands.delegate(
    borrow_tool, "tool_id:int", "member_id:int", "borrowed_at:datestr"
)
toollib_loans = commands.lister(
    "tool_loans", order="due_at", filters=("status",), int_filters=("member_id",)
)
toollib_return = commands.delegate(return_tool, "id:int", "returned_at:datestr", "damaged:flag")
toollib_renew = commands.delegate(renew_loan, "id:int", "at:datestr")
toollib_reserve = commands.delegate(
    reserve_tool, "tool_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
toollib_reservations = commands.lister(
    "tool_reservations", order="starts_at", filters=("status",), int_filters=("tool_id",)
)
toollib_pay = commands.delegate(
    pay_fine, "loan_id:int", "paid_at:datestr", "amount_cents:int", "method", "@actor"
)
toollib_payments = commands.lister(
    "tool_payments", order="paid_at", filters=("method", "status"), int_filters=("loan_id",)
)
toollib_maintenance = commands.delegate(
    record_maintenance,
    "tool_id:int",
    "serviced_at:datestr",
    "kind",
    "cost_cents:int",
    "passed:flag",
    "@actor",
)
toollib_maintenance_list = commands.lister(
    "tool_maintenance",
    order="serviced_at",
    filters=("kind", "status"),
    int_filters=("tool_id",),
)
toollib_overdue = commands.delegate(overdue_loans, "at:date")
toollib_position = commands.delegate(member_position, "member_id:int")
toollib_summary = commands.delegate(tool_library_summary, "window")

COMMANDS = commands.registry(
    "toollibrary",
    ("catalogue", "Tool categories and loan limits.", toollib_catalogue),
    ("quote", "Deposit, due date, and fine cap.", toollib_quote),
    ("tools", "Tool register (manager).", toollib_tools),
    ("tool-add", "Add a tool (manager).", toollib_tool_add),
    ("members", "Member register (manager).", toollib_members),
    ("member-add", "Register a member (manager).", toollib_member_add),
    ("borrow", "Borrow a tool (manager).", toollib_borrow),
    ("loans", "Loan register (manager).", toollib_loans),
    ("tool-return", "Return a tool, fine computed.", toollib_return),
    ("renew", "Renew a loan (manager).", toollib_renew),
    ("reserve", "Reserve a tool (manager).", toollib_reserve),
    ("reservations", "Reservation register (manager).", toollib_reservations),
    ("pay", "Pay part of a fine (manager).", toollib_pay),
    ("payments", "Payment register (manager).", toollib_payments),
    ("maintenance", "Record tool maintenance.", toollib_maintenance),
    ("maintenance-list", "Maintenance register (manager).", toollib_maintenance_list),
    ("overdue", "Loans past due (manager).", toollib_overdue),
    ("position", "One member's loans and deposits (manager).", toollib_position),
    ("summary", "Tool library summary over a window (manager).", toollib_summary),
)
