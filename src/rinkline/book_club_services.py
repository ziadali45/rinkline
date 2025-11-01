"""Service layer for the book club: transactional logic.

Constants, pure reading rules, validators, and specs live in
``book_club_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.book_club_domain import (
    CONDITIONS,
    GENRES,
    LOAN_STATUSES,
    MEETING_STATUSES,
    MEMBER_TIERS,
    REPLACEMENT_FEE_CENTS,
    discussion_minutes,
    due_at,
    finish_by,
    loan_limit,
    overdue_days,
    overdue_fee_cents,
    pace_needed,
    rating_bp,
    reading_days,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def borrow_copy(store: Store, copy_id: int, member_id: int, borrowed_at: str) -> Record:
    """Borrow a copy; tier limit and due date checked live."""
    member = store.get("book_members", member_id)
    due = due_at(borrowed_at, str(member["tier"]))
    with store.transaction():
        row = store.add(
            "book_loans",
            copy_id=copy_id,
            member_id=member_id,
            borrowed_at=borrowed_at,
            due_at=due,
        )
        store.transition("book_copies", copy_id, "on_loan")
    row["due_at"] = due
    row["member_name"] = member["name"]
    row["copies_left"] = loan_limit(str(member["tier"])) - store.count(
        "book_loans", {"member_id": member_id, "status": "borrowed"}
    )
    return row


def return_copy(store: Store, loan_id: int, returned_at: str, condition: str) -> Record:
    """Return a copy; overdue fee computed from tier and lateness."""
    if condition not in CONDITIONS:
        raise ValidationError(f"condition must be one of {', '.join(CONDITIONS)}")
    loan = store.get_in("book_loans", loan_id, ("borrowed",), "book loan")
    member = store.get("book_members", int(loan["member_id"]))
    days = overdue_days(str(loan["due_at"]), returned_at)
    fee = overdue_fee_cents(days, str(member["tier"]))
    with store.transaction():
        row = store.add(
            "book_returns",
            loan_id=loan_id,
            returned_at=returned_at,
            fee_cents=fee,
            condition=condition,
        )
        store.transition("book_loans", loan_id, "returned")
        store.patch("book_copies", int(loan["copy_id"]), condition=condition)
        store.transition("book_copies", int(loan["copy_id"]), "available")
    row["fee_cents"] = fee
    row["days_late"] = days
    return row


def report_lost(store: Store, loan_id: int, reported_at: str) -> Record:
    """Report a borrowed copy lost at the replacement fee."""
    loan = store.get_in("book_loans", loan_id, ("borrowed",), "book loan")
    with store.transaction():
        store.transition("book_loans", loan_id, "lost")
        store.transition("book_copies", int(loan["copy_id"]), "lost")
    return {
        "loan_id": loan_id,
        "copy_id": loan["copy_id"],
        "reported_at": reported_at,
        "replacement_fee_cents": REPLACEMENT_FEE_CENTS,
        "status": "lost",
    }


def reserve_copy(store: Store, copy_id: int) -> Record:
    """Reserve an available copy for the next reader in line."""
    return store.transition("book_copies", copy_id, "reserved")


def attend_meeting(store: Store, meeting_id: int, member_id: int, checked_at: str) -> Record:
    """Take a meeting seat; capacity and duplicates checked live."""
    meeting = store.get("book_meetings", meeting_id)
    row = store.add(
        "book_attendance", meeting_id=meeting_id, member_id=member_id, checked_at=checked_at
    )
    seated = store.count("book_attendance", {"meeting_id": meeting_id, "status": "recorded"})
    row["seats_left"] = int(meeting["capacity"]) - seated
    row["member_name"] = store.get("book_members", member_id)["name"]
    return row


def hold_meeting(store: Store, meeting_id: int) -> Record:
    """Mark a scheduled meeting as held."""
    return store.transition("book_meetings", meeting_id, "held")


def rate_book(store: Store, title_id: int, member_id: int, rated_at: str, stars: int) -> Record:
    """Rate a title once per member; the mean is computed exact."""
    row = store.add(
        "book_ratings", title_id=title_id, member_id=member_id, rated_at=rated_at, stars=stars
    )
    ratings = store.list("book_ratings", where={"title_id": title_id, "status": "recorded"})
    total = sum(int(item["stars"]) for item in ratings)
    row["ratings"] = len(ratings)
    row["rating_bp"] = rating_bp(total, len(ratings))
    return row


def loans_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Borrowed copies due inside a stated horizon."""
    rows = store.list_due("book_loans", "due_at", at, within_days, where={"status": "borrowed"})
    for row in rows:
        copy = store.get("book_copies", int(row["copy_id"]))
        title = store.get("book_titles", int(copy["title_id"]))
        row["title"] = title["title"]
        row["member_name"] = store.get("book_members", int(row["member_id"]))["name"]
    return rows


def overdue_loans(store: Store, at: datetime) -> list[Record]:
    """Borrowed copies already past due, with the fee so far."""
    rows = store.list("book_loans", where={"status": "borrowed"}, order="due_at")
    overdue: list[Record] = []
    for row in rows:
        days = overdue_days(str(row["due_at"]), at.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if days < 1:
            continue
        member = store.get("book_members", int(row["member_id"]))
        row["days_late"] = days
        row["fee_cents"] = overdue_fee_cents(days, str(member["tier"]))
        row["member_name"] = member["name"]
        overdue.append(row)
    return overdue


def title_position(store: Store, title_id: int) -> Record:
    """Copies, loans, meetings, and rating for one title."""
    title = store.get("book_titles", title_id)
    copies = store.list("book_copies", where={"title_id": title_id})
    ratings = store.list("book_ratings", where={"title_id": title_id, "status": "recorded"})
    total_stars = sum(int(item["stars"]) for item in ratings)
    return {
        "title_id": title_id,
        "title": title["title"],
        "author": title["author"],
        "genre": title["genre"],
        "pages": title["pages"],
        "status": title["status"],
        "copies": len(copies),
        "copies_available": sum(1 for copy in copies if copy["status"] == "available"),
        "copies_on_loan": sum(1 for copy in copies if copy["status"] == "on_loan"),
        "meetings": store.count("book_meetings", {"title_id": title_id}),
        "ratings": len(ratings),
        "rating_bp": rating_bp(total_stars, len(ratings)) if ratings else 0,
        "reading_days_at_30": reading_days(int(title["pages"]), 30),
    }


def member_position(store: Store, member_id: int) -> Record:
    """Loans, fees, ratings, and meetings for one member."""
    member = store.get("book_members", member_id)
    held = store.count("book_loans", {"member_id": member_id, "status": "borrowed"})
    if held > loan_limit(str(member["tier"])):
        raise ConflictError("member holds more copies than the tier allows")
    loan_ids = tuple(
        int(row["id"]) for row in store.list("book_loans", where={"member_id": member_id})
    )
    return {
        "member_id": member_id,
        "name": member["name"],
        "tier": member["tier"],
        "status": member["status"],
        "copies_held": held,
        "copies_left": loan_limit(str(member["tier"])) - held,
        "loans_total": len(loan_ids),
        "overdue_fees_cents": store.sum_field(
            "book_returns", "fee_cents", {"loan_id": loan_ids or (0,), "status": "recorded"}
        ),
        "ratings_given": store.count(
            "book_ratings", {"member_id": member_id, "status": "recorded"}
        ),
        "meetings_attended": store.count(
            "book_attendance", {"member_id": member_id, "status": "recorded"}
        ),
    }


def meeting_position(store: Store, meeting_id: int) -> Record:
    """Seats, attendees, and discussion length for one meeting."""
    meeting = store.get("book_meetings", meeting_id)
    title = store.get("book_titles", int(meeting["title_id"]))
    seated = store.count("book_attendance", {"meeting_id": meeting_id, "status": "recorded"})
    return {
        "meeting_id": meeting_id,
        "title": title["title"],
        "location": meeting["location"],
        "status": meeting["status"],
        "capacity": meeting["capacity"],
        "seated": seated,
        "seats_left": int(meeting["capacity"]) - seated,
        "discussion_minutes": discussion_minutes(int(title["pages"]), max(1, seated)),
        "attendees": sorted(
            str(store.get("book_members", int(row["member_id"]))["name"])
            for row in store.list(
                "book_attendance", where={"meeting_id": meeting_id, "status": "recorded"}
            )
        ),
    }


def book_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Titles, copies, loans, returns, and ratings in a window."""
    window = store.window(start, end)
    return {
        "titles_by_genre": store.group_counts("book_titles", "genre", choices=GENRES),
        "members_by_tier": store.group_counts("book_members", "tier", choices=MEMBER_TIERS),
        "copies_available": store.count("book_copies", {"status": "available"}),
        "copies_on_loan": store.count("book_copies", {"status": "on_loan"}),
        "meetings": window.count("book_meetings", "starts_at"),
        "meetings_by_status": store.group_counts(
            "book_meetings", "status", choices=MEETING_STATUSES
        ),
        "loans": window.count("book_loans", "borrowed_at"),
        "loans_by_status": store.group_counts("book_loans", "status", choices=LOAN_STATUSES),
        "returns": window.count("book_returns", "returned_at", status="recorded"),
        "overdue_fees_cents": window.total(
            "book_returns", "fee_cents", "returned_at", status="recorded"
        ),
        "ratings": window.count("book_ratings", "rated_at", status="recorded"),
        "attendance": window.count("book_attendance", "checked_at", status="recorded"),
    }


def quote_book(pages: int, pages_per_day: int, starts_at: str, tier: str) -> Record:
    """Reading days, finish date, pace, and loan terms for a shape."""
    days = reading_days(pages, pages_per_day)
    return {
        "reading_days": days,
        "finish_by": finish_by(starts_at, pages, pages_per_day),
        "pace_needed": pace_needed(pages, days),
        "loan_limit": loan_limit(tier),
        "overdue_fee_7_days_cents": overdue_fee_cents(7, tier),
    }
