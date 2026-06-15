"""Pure rules for the book club.

Loan due dates, rating arithmetic, the quote, and the
table validators live here; specs stay in domain, which
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.store_spec import creating, require_computed

GENRES = ("fiction", "mystery", "science_fiction", "fantasy", "history", "biography", "poetry")
CONDITIONS = ("new", "good", "worn", "damaged")
MEMBER_TIERS = ("reader", "patron", "junior")
# Copies a tier may hold at once, and the loan length in days.
LOAN_LIMITS = {"reader": 3, "patron": 6, "junior": 2}
LOAN_DAYS = {"reader": 28, "patron": 42, "junior": 21}
# Overdue charge per day in cents, capped so a lost month does
# not become a second purchase price.
OVERDUE_CENTS_DAY = {"reader": 20, "patron": 10, "junior": 5}
OVERDUE_CAP_CENTS = 1_500
TITLE_STATUSES = ("in_print", "out_of_print", "withdrawn")
COPY_STATUSES = ("available", "on_loan", "reserved", "lost", "withdrawn")
MEMBER_STATUSES = ("active", "suspended", "left")
MEETING_STATUSES = ("scheduled", "held", "cancelled")
LOAN_STATUSES = ("borrowed", "returned", "lost", "written_off")
REPLACEMENT_FEE_CENTS = 2_500


def loan_limit(tier: str) -> int:
    """Copies a member tier may hold borrowed at once."""
    if tier not in LOAN_LIMITS:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return LOAN_LIMITS[tier]


def loan_days(tier: str) -> int:
    """Loan length in days for a member tier."""
    if tier not in LOAN_DAYS:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return LOAN_DAYS[tier]


def due_at(borrowed_at: str, tier: str) -> str:
    """Due stamp a tier's loan length after the borrow stamp."""
    borrowed = parse_ts(borrowed_at, "borrowed_at")
    return format_ts(borrowed + timedelta(days=loan_days(tier)))


def overdue_days(due: str, returned_at: str) -> int:
    """Whole calendar days a return sits past its due date."""
    due_date = parse_ts(due, "due_at").date()
    returned_date = parse_ts(returned_at, "returned_at").date()
    return max(0, (returned_date - due_date).days)


def overdue_fee_cents(days_late: int, tier: str) -> int:
    """Overdue fee at the tier rate, capped at the club ceiling."""
    if days_late < 0:
        raise ValidationError("days_late must not be negative")
    if tier not in OVERDUE_CENTS_DAY:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return min(OVERDUE_CAP_CENTS, days_late * OVERDUE_CENTS_DAY[tier])


def reading_days(pages: int, pages_per_day: int) -> int:
    """Whole days to finish a book at a stated daily pace."""
    if pages < 1 or pages_per_day < 1:
        raise ValidationError("pages and pages_per_day must be positive")
    return (pages + pages_per_day - 1) // pages_per_day


def pace_needed(pages_left: int, days_left: int) -> int:
    """Pages per day needed to finish inside the days left."""
    if pages_left < 0 or days_left < 1:
        raise ValidationError("pages_left not negative and days_left positive")
    return (pages_left + days_left - 1) // days_left


def finish_by(starts_at: str, pages: int, pages_per_day: int) -> str:
    """Stamp a reader finishes by at a stated pace from a date."""
    starts = parse_ts(starts_at, "starts_at")
    return format_ts(starts + timedelta(days=reading_days(pages, pages_per_day)))


def rating_bp(stars_total: int, ratings: int) -> int:
    """Mean rating as basis points of a five-star ceiling."""
    if ratings < 1:
        raise ValidationError("ratings must be positive")
    if not 0 <= stars_total <= 5 * ratings:
        raise ValidationError("stars_total sits outside the ratings given")
    return stars_total * 10_000 // (5 * ratings)


def discussion_minutes(pages: int, attendees: int) -> int:
    """Meeting length the club allows a book and a room of readers."""
    if pages < 1 or attendees < 1:
        raise ValidationError("pages and attendees must be positive")
    return min(180, 30 + pages // 10 + attendees * 2)


def meeting_window(meeting: Record) -> tuple[datetime, datetime]:
    """Parsed start and end of a meeting row, for due lists."""
    return parse_ts(str(meeting["starts_at"])), parse_ts(str(meeting["ends_at"]))


def _check_copy(store: Store, values: Record) -> None:
    title = store.get("book_titles", int(values["title_id"]))
    if creating(values) and title["status"] == "withdrawn":
        raise ConflictError("a withdrawn title takes no new copies")


def _check_meeting(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "book meeting")
    title = store.get("book_titles", int(values["title_id"]))
    if creating(values) and title["status"] == "withdrawn":
        raise ConflictError("a withdrawn title holds no meeting")


def _check_loan(store: Store, values: Record) -> None:
    borrowed = parse_ts(str(values["borrowed_at"]), "borrowed_at")
    due = parse_ts(str(values["due_at"]), "due_at")
    require_order(borrowed, due, "book loan")
    if not creating(values):
        return
    copy = store.get("book_copies", int(values["copy_id"]))
    member = store.get("book_members", int(values["member_id"]))
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    if copy["status"] != "available":
        raise ConflictError(f"copy is {copy['status']}")
    held = store.count("book_loans", {"member_id": member["id"], "status": "borrowed"})
    limit = loan_limit(str(member["tier"]))
    if held >= limit:
        raise ConflictError(f"member tier {member['tier']} borrows at most {limit} copies")
    expected = due_at(str(values["borrowed_at"]), str(member["tier"]))
    if str(values["due_at"]) != expected:
        raise ValidationError(f"due_at for tier {member['tier']} is {expected}")


def _check_return(store: Store, values: Record) -> None:
    loan = store.get("book_loans", int(values["loan_id"]))
    member = store.get("book_members", int(loan["member_id"]))
    days = overdue_days(str(loan["due_at"]), str(values["returned_at"]))
    expected = overdue_fee_cents(days, str(member["tier"]))
    require_computed(values, "fee_cents", expected)
    if creating(values) and loan["status"] != "borrowed":
        raise ConflictError(f"loan is {loan['status']}")


def _check_rating(store: Store, values: Record) -> None:
    member = store.get("book_members", int(values["member_id"]))
    store.get("book_titles", int(values["title_id"]))
    if creating(values) and member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    if creating(values):
        same = store.count(
            "book_ratings",
            {
                "title_id": values["title_id"],
                "member_id": values["member_id"],
                "status": "recorded",
            },
        )
        if same:
            raise ConflictError("member has already rated this title")


def _check_attendance(store: Store, values: Record) -> None:
    meeting = store.get("book_meetings", int(values["meeting_id"]))
    member = store.get("book_members", int(values["member_id"]))
    if not creating(values):
        return
    if meeting["status"] != "scheduled":
        raise ConflictError(f"meeting is {meeting['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    seated = store.count("book_attendance", {"meeting_id": meeting["id"], "status": "recorded"})
    if seated >= int(meeting["capacity"]):
        raise ConflictError(f"meeting is full at {meeting['capacity']} seats")
    same = store.count(
        "book_attendance",
        {
            "meeting_id": meeting["id"],
            "member_id": member["id"],
            "status": "recorded",
        },
    )
    if same:
        raise ConflictError("member already holds a seat at this meeting")
