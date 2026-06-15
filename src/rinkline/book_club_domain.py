"""Domain layer for the book club: titles, copies, loans, meetings.

Split from ``book_club_services`` so the declarative half reads
separately from the transactional service functions;
``book_club`` wires the CLI. Pages and days are whole counts,
ratings basis points of five stars, fees integer cents, and
every loan and meeting carries explicit operator dates.
"""

from __future__ import annotations

from rinkline.book_club_scoring import CONDITIONS as CONDITIONS
from rinkline.book_club_scoring import COPY_STATUSES as COPY_STATUSES
from rinkline.book_club_scoring import GENRES as GENRES
from rinkline.book_club_scoring import LOAN_DAYS as LOAN_DAYS
from rinkline.book_club_scoring import LOAN_LIMITS as LOAN_LIMITS
from rinkline.book_club_scoring import LOAN_STATUSES as LOAN_STATUSES
from rinkline.book_club_scoring import MEETING_STATUSES as MEETING_STATUSES
from rinkline.book_club_scoring import MEMBER_STATUSES as MEMBER_STATUSES
from rinkline.book_club_scoring import MEMBER_TIERS as MEMBER_TIERS
from rinkline.book_club_scoring import OVERDUE_CAP_CENTS as OVERDUE_CAP_CENTS
from rinkline.book_club_scoring import OVERDUE_CENTS_DAY as OVERDUE_CENTS_DAY
from rinkline.book_club_scoring import REPLACEMENT_FEE_CENTS as REPLACEMENT_FEE_CENTS
from rinkline.book_club_scoring import TITLE_STATUSES as TITLE_STATUSES
from rinkline.book_club_scoring import _check_attendance as _check_attendance
from rinkline.book_club_scoring import _check_copy as _check_copy
from rinkline.book_club_scoring import _check_loan as _check_loan
from rinkline.book_club_scoring import _check_meeting as _check_meeting
from rinkline.book_club_scoring import _check_rating as _check_rating
from rinkline.book_club_scoring import _check_return as _check_return
from rinkline.book_club_scoring import discussion_minutes as discussion_minutes
from rinkline.book_club_scoring import due_at as due_at
from rinkline.book_club_scoring import finish_by as finish_by
from rinkline.book_club_scoring import loan_days as loan_days
from rinkline.book_club_scoring import loan_limit as loan_limit
from rinkline.book_club_scoring import meeting_window as meeting_window
from rinkline.book_club_scoring import overdue_days as overdue_days
from rinkline.book_club_scoring import overdue_fee_cents as overdue_fee_cents
from rinkline.book_club_scoring import pace_needed as pace_needed
from rinkline.book_club_scoring import rating_bp as rating_bp
from rinkline.book_club_scoring import reading_days as reading_days
from rinkline.store import count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

TITLE_SPEC = spec(
    "book_titles",
    code=text(max_length=20),
    title=text(max_length=100),
    author=text(max_length=60),
    genre=text(choices=GENRES),
    pages=count(minimum=1, maximum=10_000),
    published_year=count(minimum=1000, maximum=2100),
    status=status("in_print", TITLE_STATUSES),
    unique=("code",),
    transitions={
        "in_print": ("out_of_print", "withdrawn"),
        "out_of_print": ("in_print", "withdrawn"),
    },
)

COPY_SPEC = spec(
    "book_copies",
    title_id=ref(),
    code=text(max_length=20),
    condition=text(choices=CONDITIONS),
    shelf=text(max_length=20),
    status=status("available", COPY_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_loan", "reserved", "lost", "withdrawn"),
        "on_loan": ("available", "lost"),
        "reserved": ("available", "on_loan", "withdrawn"),
    },
    validate=_check_copy,
)

MEMBER_SPEC = spec(
    "book_members",
    name=text(),
    email=email("email"),
    tier=text(choices=MEMBER_TIERS),
    joined_at=stamp(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

MEETING_SPEC = spec(
    "book_meetings",
    title_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    location=text(max_length=60),
    capacity=count(minimum=1, maximum=200),
    status=status("scheduled", MEETING_STATUSES),
    transitions={"scheduled": ("held", "cancelled")},
    validate=_check_meeting,
)

LOAN_SPEC = spec(
    "book_loans",
    copy_id=ref(),
    member_id=ref(),
    borrowed_at=stamp(),
    due_at=stamp(),
    status=status("borrowed", LOAN_STATUSES),
    transitions={"borrowed": ("returned", "lost", "written_off")},
    validate=_check_loan,
)

RETURN_SPEC = recorded_spec(
    "book_returns",
    loan_id=ref(),
    returned_at=stamp(),
    fee_cents=money(),
    condition=text(choices=CONDITIONS),
    validate=_check_return,
)

RATING_SPEC = recorded_spec(
    "book_ratings",
    title_id=ref(),
    member_id=ref(),
    rated_at=stamp(),
    stars=count(minimum=1, maximum=5),
    validate=_check_rating,
)

ATTENDANCE_SPEC = recorded_spec(
    "book_attendance",
    meeting_id=ref(),
    member_id=ref(),
    checked_at=stamp(),
    validate=_check_attendance,
)

SPECS = specs_of(
    TITLE_SPEC,
    COPY_SPEC,
    MEMBER_SPEC,
    MEETING_SPEC,
    LOAN_SPEC,
    RETURN_SPEC,
    RATING_SPEC,
    ATTENDANCE_SPEC,
)
