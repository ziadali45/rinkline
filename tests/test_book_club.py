"""Book club: tier loans, overdue fees, meetings, ratings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import book_club as book
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _title(store: Store, code: str = "BK-1", pages: int = 320) -> Record:
    return store.create(
        "book_titles",
        {
            "code": code,
            "title": "The Left Hand of Darkness",
            "author": "Ursula Le Guin",
            "genre": "science_fiction",
            "pages": pages,
            "published_year": 1969,
        },
    )


def _copy(store: Store, title_id: int, code: str = "CP-1") -> Record:
    return store.create(
        "book_copies",
        {"title_id": title_id, "code": code, "condition": "good", "shelf": "A3"},
    )


def _member(store: Store, tier: str = "reader", email: str = "mia@example.org") -> Record:
    return store.create(
        "book_members",
        {
            "name": "Member Mia",
            "email": email,
            "tier": tier,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def test_tier_terms_reading_pace_and_ratings_exact() -> None:
    assert book.loan_limit("reader") == 3
    assert book.loan_limit("patron") == 6
    assert book.loan_days("junior") == 21
    assert book.due_at("2027-01-01T09:00:00Z", "reader") == "2027-01-29T09:00:00Z"
    assert book.due_at("2027-01-01T09:00:00Z", "patron") == "2027-02-12T09:00:00Z"
    assert book.overdue_days("2027-01-29T09:00:00Z", "2027-02-05T09:00:00Z") == 7
    assert book.overdue_days("2027-01-29T09:00:00Z", "2027-01-20T09:00:00Z") == 0
    assert book.overdue_fee_cents(7, "reader") == 140
    assert book.overdue_fee_cents(7, "junior") == 35
    assert book.overdue_fee_cents(365, "reader") == 1_500
    assert book.reading_days(320, 30) == 11
    assert book.reading_days(300, 30) == 10
    assert book.pace_needed(320, 11) == 30
    assert book.finish_by("2027-01-01T09:00:00Z", 320, 30) == "2027-01-12T09:00:00Z"
    assert book.rating_bp(9, 2) == 9_000
    assert book.rating_bp(5, 1) == 10_000
    assert book.discussion_minutes(320, 10) == 82
    assert book.grams_from_kg(Decimal("0.4")) == 400
    quote = book.quote_book(320, 30, "2027-01-01T09:00:00Z", "reader")
    assert quote["reading_days"] == 11
    assert quote["overdue_fee_7_days_cents"] == 140
    with pytest.raises(ValidationError, match="tier must be"):
        book.loan_limit("founder")
    with pytest.raises(ValidationError, match="pages"):
        book.reading_days(0, 30)
    with pytest.raises(ValidationError, match="stars_total"):
        book.rating_bp(11, 2)


def test_borrow_limit_due_date_and_return_fee(store: Store) -> None:
    title = _title(store)
    copies = [_copy(store, int(title["id"]), code=f"CP-{index}") for index in range(1, 5)]
    member = _member(store)
    loan = book.borrow_copy(store, int(copies[0]["id"]), int(member["id"]), "2027-01-01T09:00:00Z")
    assert loan["due_at"] == "2027-01-29T09:00:00Z"
    assert loan["copies_left"] == 2
    assert store.get("book_copies", int(copies[0]["id"]))["status"] == "on_loan"
    book.borrow_copy(store, int(copies[1]["id"]), int(member["id"]), "2027-01-02T09:00:00Z")
    book.borrow_copy(store, int(copies[2]["id"]), int(member["id"]), "2027-01-03T09:00:00Z")
    with pytest.raises(ConflictError, match="at most 3"):
        book.borrow_copy(store, int(copies[3]["id"]), int(member["id"]), "2027-01-04T09:00:00Z")
    returned = book.return_copy(store, int(loan["id"]), "2027-02-05T09:00:00Z", "worn")
    assert returned["days_late"] == 7
    assert returned["fee_cents"] == 140
    assert store.get("book_copies", int(copies[0]["id"]))["status"] == "available"
    assert store.get("book_copies", int(copies[0]["id"]))["condition"] == "worn"
    position = book.member_position(store, int(member["id"]))
    assert position["copies_held"] == 2
    assert position["overdue_fees_cents"] == 140


def test_lost_copy_and_reserve(store: Store) -> None:
    title = _title(store)
    copy = _copy(store, int(title["id"]))
    spare = _copy(store, int(title["id"]), code="CP-2")
    member = _member(store, tier="patron")
    loan = book.borrow_copy(store, int(copy["id"]), int(member["id"]), "2027-01-01T09:00:00Z")
    lost = book.report_lost(store, int(loan["id"]), "2027-01-20T09:00:00Z")
    assert lost["replacement_fee_cents"] == 2_500
    assert store.get("book_copies", int(copy["id"]))["status"] == "lost"
    reserved = book.reserve_copy(store, int(spare["id"]))
    assert reserved["status"] == "reserved"
    with pytest.raises(ConflictError, match="copy is reserved"):
        book.borrow_copy(store, int(spare["id"]), int(member["id"]), "2027-01-21T09:00:00Z")


def test_meeting_capacity_attendance_and_position(store: Store) -> None:
    title = _title(store)
    meeting = store.create(
        "book_meetings",
        {
            "title_id": title["id"],
            "starts_at": "2027-02-10T19:00:00Z",
            "ends_at": "2027-02-10T20:30:00Z",
            "location": "Reading Room",
            "capacity": 2,
        },
    )
    first = _member(store)
    second = _member(store, email="ben@example.org")
    third = _member(store, email="cy@example.org")
    seat = book.attend_meeting(store, int(meeting["id"]), int(first["id"]), "2027-01-05T09:00:00Z")
    assert seat["seats_left"] == 1
    with pytest.raises(ConflictError, match="already holds"):
        book.attend_meeting(store, int(meeting["id"]), int(first["id"]), "2027-01-05T09:05:00Z")
    book.attend_meeting(store, int(meeting["id"]), int(second["id"]), "2027-01-06T09:00:00Z")
    with pytest.raises(ConflictError, match="full at 2"):
        book.attend_meeting(store, int(meeting["id"]), int(third["id"]), "2027-01-07T09:00:00Z")
    position = book.meeting_position(store, int(meeting["id"]))
    assert position["seated"] == 2
    assert position["seats_left"] == 0
    assert position["discussion_minutes"] == 66
    held = book.hold_meeting(store, int(meeting["id"]))
    assert held["status"] == "held"


def test_ratings_once_per_member_and_title_position(store: Store) -> None:
    title = _title(store)
    _copy(store, int(title["id"]))
    first = _member(store)
    second = _member(store, email="ben@example.org")
    rated = book.rate_book(store, int(title["id"]), int(first["id"]), "2027-01-15T09:00:00Z", 5)
    assert rated["rating_bp"] == 10_000
    with pytest.raises(ConflictError, match="already rated"):
        book.rate_book(store, int(title["id"]), int(first["id"]), "2027-01-16T09:00:00Z", 4)
    again = book.rate_book(store, int(title["id"]), int(second["id"]), "2027-01-17T09:00:00Z", 4)
    assert again["ratings"] == 2
    assert again["rating_bp"] == 9_000
    position = book.title_position(store, int(title["id"]))
    assert position["copies"] == 1
    assert position["copies_available"] == 1
    assert position["ratings"] == 2
    assert position["rating_bp"] == 9_000
    assert position["reading_days_at_30"] == 11


def test_loans_due_overdue_and_summary(store: Store) -> None:
    title = _title(store)
    copy = _copy(store, int(title["id"]))
    member = _member(store)
    book.borrow_copy(store, int(copy["id"]), int(member["id"]), "2027-01-01T09:00:00Z")
    due = book.loans_due(store, JAN, 60)
    assert len(due) == 1
    assert due[0]["title"] == "The Left Hand of Darkness"
    assert due[0]["days_left"] == 28
    assert book.loans_due(store, JAN, 10) == []
    overdue = book.overdue_loans(store, datetime(2027, 2, 5, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["days_late"] == 7
    assert overdue[0]["fee_cents"] == 140
    summary = book.book_summary(store, JAN, MAR)
    assert summary["loans"] == 1
    assert summary["copies_on_loan"] == 1
    assert summary["titles_by_genre"]["science_fiction"] == 1
    assert summary["members_by_tier"]["reader"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "bookclub quote")
    require_permission(ctx_factory("operator").actor, "bookclub borrow")
    require_permission(ctx_factory("operator").actor, "bookclub rate")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "bookclub members")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "bookclub lost")
    require_permission(ctx_factory("manager").actor, "bookclub summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "book club",
        [
            viewer(
                book.book_catalogue, {}, save="catalogue", checks=(("contains:genres", "fiction"),)
            ),
            manager(
                book.book_title_add,
                {
                    "code": "BK-9",
                    "title": "The Left Hand of Darkness",
                    "author": "Ursula Le Guin",
                    "genre": "science_fiction",
                    "pages": "320",
                    "published_year": "1969",
                },
                save="title",
            ),
            manager(
                book.book_copy_add,
                {"title_id": ref("title"), "code": "CP-9", "condition": "good", "shelf": "A3"},
                save="copy",
            ),
            manager(
                book.book_copy_add,
                {"title_id": ref("title"), "code": "CP-10", "condition": "new", "shelf": "A3"},
                save="spare",
            ),
            operator(
                book.book_copy_reserve, {"copy_id": ref("spare")}, checks=(("status", "reserved"),)
            ),
            manager(
                book.book_member_add,
                {
                    "name": "Member Mia",
                    "email": "mia@example.org",
                    "tier": "reader",
                    "joined_at": "2026-09-01T09:00:00Z",
                },
                save="member",
            ),
            manager(
                book.book_meeting_add,
                {
                    "title_id": ref("title"),
                    "starts_at": "2027-02-10T19:00:00Z",
                    "ends_at": "2027-02-10T20:30:00Z",
                    "location": "Reading Room",
                    "capacity": "12",
                },
                save="meeting",
            ),
            operator(
                book.book_meeting_attend,
                {
                    "meeting_id": ref("meeting"),
                    "member_id": ref("member"),
                    "checked_at": "2027-01-05T09:00:00Z",
                },
                save="seat",
                checks=(("seats_left", 11),),
            ),
            operator(
                book.book_meeting_hold, {"meeting_id": ref("meeting")}, checks=(("status", "held"),)
            ),
            operator(
                book.book_borrow,
                {
                    "copy_id": ref("copy"),
                    "member_id": ref("member"),
                    "borrowed_at": "2027-01-01T09:00:00Z",
                },
                save="loan",
                checks=(("due_at", "2027-01-29T09:00:00Z"),),
            ),
            operator(
                book.book_return,
                {
                    "loan_id": ref("loan"),
                    "returned_at": "2027-02-05T09:00:00Z",
                    "condition": "worn",
                },
                save="returned",
                checks=(("fee_cents", 140),),
            ),
            operator(
                book.book_rate,
                {
                    "title_id": ref("title"),
                    "member_id": ref("member"),
                    "rated_at": "2027-01-15T09:00:00Z",
                    "stars": "5",
                },
                save="rated",
                checks=(("rating_bp", 10000),),
            ),
            manager(book.book_titles, {"genre": "science_fiction"}, checks=(("len", 1),)),
            manager(book.book_copies, {"title_id": ref("title")}, checks=(("len", 2),)),
            manager(book.book_members, {"tier": "reader"}, checks=(("len", 1),)),
            manager(book.book_meetings, {"title_id": ref("title")}, checks=(("len", 1),)),
            manager(book.book_loans, {"status": "returned"}, checks=(("len", 1),)),
            manager(book.book_ratings, {"title_id": ref("title")}, checks=(("len", 1),)),
            manager(
                book.book_loans_due,
                {"at": "2027-01-01T09:00:00Z", "within_days": "90"},
                checks=(("", []),),
            ),
            manager(book.book_overdue, {"at": "2027-02-05T09:00:00Z"}, checks=(("", []),)),
            manager(
                book.book_title_position,
                {"title_id": ref("title")},
                save="title_pos",
                checks=(("rating_bp", 10000),),
            ),
            manager(
                book.book_member_position,
                {"member_id": ref("member")},
                save="member_pos",
                checks=(("overdue_fees_cents", 140),),
            ),
            manager(
                book.book_meeting_position,
                {"meeting_id": ref("meeting")},
                save="meeting_pos",
                checks=(("seated", 1),),
            ),
            manager(
                book.book_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
                save="summary",
                checks=(("returns", 1),),
            ),
            viewer(
                book.book_quote,
                {
                    "pages": "320",
                    "pages_per_day": "30",
                    "starts_at": "2027-01-01T09:00:00Z",
                    "tier": "reader",
                },
                save="quote",
                checks=(("reading_days", 11),),
            ),
            operator(
                book.book_borrow,
                {
                    "copy_id": ref("copy"),
                    "member_id": ref("member"),
                    "borrowed_at": "2027-02-06T09:00:00Z",
                },
                save="second_loan",
            ),
            manager(
                book.book_lost,
                {"loan_id": ref("second_loan"), "reported_at": "2027-02-20T09:00:00Z"},
                save="lost",
                checks=(("replacement_fee_cents", 2500),),
            ),
        ],
    )
