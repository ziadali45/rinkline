"""Book club: titles, copies, members, meetings, loans, ratings.

Rules unique to this slice:
- Loan length, copy limit, and overdue rate all follow the
  member tier; the due date is computed from the borrow date
  and a return's fee from whole days late, capped.
- A copy moves available to on_loan to available in the same
  transaction as its loan, and a lost copy charges the stated
  replacement fee instead of drifting off the shelf list.
- A member rates a title once and holds one seat per meeting;
  meeting capacity counts recorded attendance.
- Member names and emails are sensitive: registers, positions,
  due lists, and the summary need a manager. Borrowing,
  returning, attending, and rating are operator work; catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.book_club_domain import (
    ATTENDANCE_SPEC,
    CONDITIONS,
    COPY_SPEC,
    GENRES,
    LOAN_DAYS,
    LOAN_LIMITS,
    LOAN_SPEC,
    MEETING_SPEC,
    MEMBER_SPEC,
    MEMBER_TIERS,
    RATING_SPEC,
    RETURN_SPEC,
    SPECS,
    TITLE_SPEC,
    basis_points,
    discussion_minutes,
    due_at,
    finish_by,
    grams_from_kg,
    loan_days,
    loan_limit,
    overdue_days,
    overdue_fee_cents,
    pace_needed,
    rating_bp,
    reading_days,
)
from rinkline.book_club_services import (
    attend_meeting,
    book_summary,
    borrow_copy,
    hold_meeting,
    loans_due,
    meeting_position,
    member_position,
    overdue_loans,
    quote_book,
    rate_book,
    report_lost,
    reserve_copy,
    return_copy,
    title_position,
)

__all__ = [
    "ATTENDANCE_SPEC",
    "CONDITIONS",
    "COPY_SPEC",
    "GENRES",
    "LOAN_DAYS",
    "LOAN_LIMITS",
    "LOAN_SPEC",
    "MEETING_SPEC",
    "MEMBER_SPEC",
    "MEMBER_TIERS",
    "RATING_SPEC",
    "RETURN_SPEC",
    "SPECS",
    "TITLE_SPEC",
    "attend_meeting",
    "basis_points",
    "book_summary",
    "borrow_copy",
    "discussion_minutes",
    "due_at",
    "finish_by",
    "grams_from_kg",
    "hold_meeting",
    "loan_days",
    "loan_limit",
    "loans_due",
    "meeting_position",
    "member_position",
    "overdue_days",
    "overdue_fee_cents",
    "overdue_loans",
    "pace_needed",
    "quote_book",
    "rate_book",
    "rating_bp",
    "reading_days",
    "report_lost",
    "reserve_copy",
    "return_copy",
    "title_position",
]

# -- CLI layer -------------------------------------------------------
book_catalogue = commands.catalogue_of(genres=GENRES, member_tiers=MEMBER_TIERS)
book_quote = commands.calculator(quote_book, "pages:int", "pages_per_day:int", "starts_at", "tier")
book_titles = commands.lister("book_titles", order="title", filters=("genre", "status"))
book_title_add = commands.creator(
    "book_titles", ("code", "title", "author", "genre", "pages", "published_year")
)
book_copies = commands.lister(
    "book_copies", order="code", filters=("condition", "status"), int_filters=("title_id",)
)
book_copy_add = commands.creator("book_copies", ("title_id", "code", "condition", "shelf"))
book_copy_reserve = commands.delegate(reserve_copy, "copy_id:int")
book_members = commands.lister("book_members", order="name", filters=("tier", "status"))
book_member_add = commands.creator("book_members", ("name", "email", "tier", "joined_at"))
book_meetings = commands.lister(
    "book_meetings", order="starts_at", filters=("status",), int_filters=("title_id",)
)
book_meeting_add = commands.creator(
    "book_meetings", ("title_id", "starts_at", "ends_at", "location", "capacity")
)
book_meeting_attend = commands.delegate(
    attend_meeting, "meeting_id:int", "member_id:int", "checked_at:datestr"
)
book_meeting_hold = commands.delegate(hold_meeting, "meeting_id:int")
book_borrow = commands.delegate(borrow_copy, "copy_id:int", "member_id:int", "borrowed_at:datestr")
book_return = commands.delegate(return_copy, "loan_id:int", "returned_at:datestr", "condition")
book_lost = commands.delegate(report_lost, "loan_id:int", "reported_at:datestr")
book_loans = commands.lister("book_loans", order="due_at", filters=("status",))
book_rate = commands.delegate(
    rate_book, "title_id:int", "member_id:int", "rated_at:datestr", "stars:int"
)
book_ratings = commands.lister("book_ratings", order="rated_at", int_filters=("title_id",))
book_loans_due = commands.delegate(loans_due, "at:date", "within_days:int=90")
book_overdue = commands.delegate(overdue_loans, "at:date")
book_title_position = commands.delegate(title_position, "title_id:int")
book_member_position = commands.delegate(member_position, "member_id:int")
book_meeting_position = commands.delegate(meeting_position, "meeting_id:int")
book_summary_cmd = commands.delegate(book_summary, "window")

COMMANDS = commands.registry(
    "bookclub",
    ("catalogue", "Genres and member tiers.", book_catalogue),
    ("quote", "Reading days and loan terms.", book_quote),
    ("titles", "Title register (manager).", book_titles),
    ("title-add", "Add a title (manager).", book_title_add),
    ("copies", "Copy register (manager).", book_copies),
    ("copy-add", "Add a copy (manager).", book_copy_add),
    ("copy-reserve", "Reserve an available copy.", book_copy_reserve),
    ("members", "Member register (manager).", book_members),
    ("member-add", "Register a member (manager).", book_member_add),
    ("meetings", "Meeting register (manager).", book_meetings),
    ("meeting-add", "Add a meeting (manager).", book_meeting_add),
    ("meeting-attend", "Take a meeting seat.", book_meeting_attend),
    ("meeting-hold", "Mark a meeting held.", book_meeting_hold),
    ("borrow", "Borrow a copy.", book_borrow),
    ("return", "Return a borrowed copy.", book_return),
    ("lost", "Report a borrowed copy lost (manager).", book_lost),
    ("loans", "Loan register (manager).", book_loans),
    ("rate", "Rate a title.", book_rate),
    ("ratings", "Rating register (manager).", book_ratings),
    ("loans-due", "Loans due soon (manager).", book_loans_due),
    ("overdue", "Overdue loans with fees (manager).", book_overdue),
    ("title-position", "One title's copies and rating (manager).", book_title_position),
    ("member-position", "One member's loans (manager).", book_member_position),
    ("meeting-position", "One meeting's seats (manager).", book_meeting_position),
    ("summary", "Book club summary over a window (manager).", book_summary_cmd),
)
