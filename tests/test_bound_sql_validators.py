"""Bound-SQL validators: identical refusals without whole-table scans.

Mailing consent and suppression are exercised for real here: the
180k grade found them barely covered. Every summary is also
checked empty, where an aggregate must report zeroes rather than
the empty list a Python scan folded.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import conversion, lockers, lockers_waitlist, mailing, referrals, trophies
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _list(store: Store, name: str = "Members") -> Record:
    return store.create(
        "mailing_lists", {"name": name, "purpose": "fixture news", "send_cap_per_day": 1_000}
    )


def _subscribe(store: Store, list_id: int, address: str, consent_at: str, basis: str) -> Record:
    return store.create(
        "mailing_subscribers",
        {
            "list_id": list_id,
            "address": address,
            "consent_basis": basis,
            "consent_at": consent_at,
        },
    )


def test_mailing_consent_duplicate_and_list_state(store: Store) -> None:
    mailing_list = _list(store)
    empty = mailing.list_position(store, int(mailing_list["id"]))
    assert (empty["subscribed"], empty["unsubscribed"], empty["suppressed"]) == (0, 0, 0)
    assert empty["by_consent_basis"] == dict.fromkeys(mailing.CONSENT_BASES, 0)
    assert mailing.mailing_summary(store, JAN, FEB)["campaigns"] == 0
    _subscribe(
        store, int(mailing_list["id"]), "Fan@Example.com", "2027-01-01T09:00:00Z", "membership"
    )
    with pytest.raises(ConflictError, match="already subscribed"):
        _subscribe(
            store, int(mailing_list["id"]), "fan@example.COM", "2027-01-02T09:00:00Z", "membership"
        )
    # The same address on a different list is a different consent.
    other = _list(store, "Sponsors")
    _subscribe(
        store, int(other["id"]), "fan@example.com", "2027-01-02T09:00:00Z", "ticket_purchase"
    )
    store.transition("mailing_lists", int(other["id"]), "paused")
    with pytest.raises(ConflictError, match="is paused"):
        _subscribe(store, int(other["id"]), "new@example.com", "2027-01-03T09:00:00Z", "membership")
    with pytest.raises(ValidationError):
        _subscribe(
            store, int(mailing_list["id"]), "x@example.com", "2027-01-03T09:00:00Z", "imported"
        )


def test_mailing_unsubscribe_resubscribe_needs_fresh_consent(store: Store) -> None:
    mailing_list = _list(store)
    list_id = int(mailing_list["id"])
    subscriber = _subscribe(
        store, list_id, "fan@example.com", "2027-01-01T09:00:00Z", "explicit_signup"
    )
    with pytest.raises(ValidationError, match="precede consent"):
        mailing.unsubscribe(store, int(subscriber["id"]), "2026-12-31T09:00:00Z")
    mailing.unsubscribe(store, int(subscriber["id"]), "2027-02-01T09:00:00Z")
    # Consent dated at or before the unsubscribe is stale, both ways.
    for stale in ("2027-01-15T09:00:00Z", "2027-02-01T09:00:00Z"):
        with pytest.raises(ConflictError, match="fresh consent"):
            _subscribe(store, list_id, "FAN@example.com", stale, "explicit_signup")
    fresh = _subscribe(store, list_id, "fan@example.com", "2027-02-02T09:00:00Z", "explicit_signup")
    assert fresh["status"] == "subscribed"
    position = mailing.list_position(store, list_id)
    assert (position["subscribed"], position["unsubscribed"]) == (1, 1)
    assert position["by_consent_basis"]["explicit_signup"] == 2


def test_mailing_campaign_suppresses_hard_bounces_once(store: Store) -> None:
    mailing_list = _list(store)
    list_id = int(mailing_list["id"])
    _subscribe(store, list_id, "dead@example.com", "2027-01-01T09:00:00Z", "membership")
    _subscribe(store, list_id, "live@example.com", "2027-01-01T09:00:00Z", "event_registration")
    gone = _subscribe(store, list_id, "gone@example.com", "2027-01-01T09:00:00Z", "membership")
    mailing.unsubscribe(store, int(gone["id"]), "2027-01-10T09:00:00Z")
    campaign = mailing.record_campaign(
        store,
        list_id,
        "January fixtures",
        "2027-01-20T09:00:00Z",
        recipients=100,
        bounces=10,
        unsubscribes=1,
        hard_bounced=[
            "DEAD@example.com",
            "dead@example.com",
            "gone@example.com",
            "ghost@example.com",
        ],
    )
    # Only the subscribed hard bounce suppresses, and only once,
    # however the address is cased or repeated in the report.
    assert campaign["suppressed"] == 1
    assert campaign["bounce_rate_bps"] == 1_000
    assert campaign["status"] == "flagged"  # over the 500 bps cleaning flag
    assert campaign["needs_cleaning"] is True
    position = mailing.list_position(store, list_id)
    assert (position["subscribed"], position["unsubscribed"], position["suppressed"]) == (1, 1, 1)
    with pytest.raises(ConflictError, match="suppressed after a hard bounce"):
        _subscribe(store, list_id, "dead@example.com", "2027-03-01T09:00:00Z", "explicit_signup")
    summary = mailing.mailing_summary(store, JAN, FEB)
    assert summary == {
        "campaigns": 1,
        "flagged": 1,
        "recipients": 100,
        "bounces": 10,
        "bounce_rate_bps": 1_000,
        "unsubscribes": 1,
        "lists_active": 1,
    }
    # Half-open window: a February campaign stays out of January.
    mailing.record_campaign(store, list_id, "February", "2027-02-01T00:00:00Z", 50, 0, 0, [])
    assert mailing.mailing_summary(store, JAN, FEB)["campaigns"] == 1


def test_trophies_winner_uniqueness_and_summary_boundaries(store: Store) -> None:
    assert trophies.honours_list(store, "2027") == []
    empty = trophies.trophies_summary(store, JAN)
    assert empty == {
        "trophies": 0,
        "in_cabinet": 0,
        "on_loan": 0,
        "overdue_returns": 0,
        "stale_valuations": 0,
        "insured_value_cents": 0,
    }
    trophy = store.create(
        "trophies",
        {
            "name": "Winter Cup",
            "competition": "League",
            "material": "silver",
            "insurance_value_cents": 250_000,
            "valued_at": "2026-01-01T09:00:00Z",
            "cabinet_position": "A1",
        },
    )

    def record_winner(name: str, won_at: str) -> Record:
        return store.create(
            "trophy_winners",
            {
                "trophy_id": trophy["id"],
                "season": "2027",
                "winner_name": name,
                "engraved_text": f"{name} 2027",
                "won_at": won_at,
            },
        )

    winner = record_winner("Jo", "2027-01-15T09:00:00Z")
    with pytest.raises(ConflictError, match="already has a 2027 winner"):
        record_winner("Sam", "2027-01-16T09:00:00Z")
    honours = trophies.honours_list(store, "2027")
    assert honours[0]["winner_name"] == "Jo"
    store.transition("trophy_winners", int(winner["id"]), "void")
    record_winner("Sam", "2027-01-16T09:00:00Z")
    # Exactly a year old is not stale; one second past it is.
    at_year = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
    assert trophies.trophies_summary(store, at_year)["stale_valuations"] == 0
    past = datetime(2027, 1, 1, 9, 0, 1, tzinfo=UTC)
    summary = trophies.trophies_summary(store, past)
    assert (summary["stale_valuations"], summary["insured_value_cents"]) == (1, 250_000)


def test_conversion_live_conflict_and_position_aggregates(store: Store, sheet: Record) -> None:
    assert conversion.conversion_summary(store, JAN, FEB)["conversions"] == 0

    def plan_conversion(kind: str, starts: str, ends: str, cost: int = 0) -> Record:
        return store.create(
            "floor_conversions",
            {
                "sheet_id": sheet["id"],
                "event_kind": kind,
                "starts_at": starts,
                "ends_at": ends,
                "crew_size": 6,
                "cost_cents": cost,
            },
        )

    plan = plan_conversion("concert", "2027-05-01T08:00:00Z", "2027-05-03T08:00:00Z", 120_000)
    position = conversion.conversion_position(store, int(plan["id"]), JAN)
    assert (position["thickness_checks"], position["latest_thickness_mm"]) == (0, None)
    assert position["skating_ready"] is False
    with pytest.raises(ConflictError, match="already has conversion"):
        plan_conversion("banquet", "2027-06-01T08:00:00Z", "2027-06-02T08:00:00Z")
    store.transition("floor_conversions", int(plan["id"]), "cancelled")
    second = plan_conversion("banquet", "2027-06-01T08:00:00Z", "2027-06-02T08:00:00Z")
    assert second["status"] == "planned"
    summary = conversion.conversion_summary(
        store, datetime(2027, 5, 1, tzinfo=UTC), datetime(2027, 7, 1, tzinfo=UTC)
    )
    assert summary["conversions"] == 2
    assert summary["by_event_kind"]["concert"] == 1
    assert summary["panels_laid"] == 1_800


def test_referral_claim_and_waitlist_queue_in_sql(store: Store, ctx_factory: Ctx) -> None:
    code = store.create(
        "referral_codes",
        {
            "owner_name": "Jo",
            "owner_email": "jo@example.com",
            "code": "ABC-1234",
            "issued_at": "2027-01-01T09:00:00Z",
        },
    )
    store.create(
        "referrals",
        {
            "code_id": code["id"],
            "referred_name": "Sam",
            "referred_email": "Sam@Example.com",
            "signed_up_at": "2027-01-02T09:00:00Z",
        },
    )
    with pytest.raises(ConflictError, match="already referred"):
        store.create(
            "referrals",
            {
                "code_id": code["id"],
                "referred_name": "Sam Again",
                "referred_email": "sam@example.COM",
                "signed_up_at": "2027-01-03T09:00:00Z",
            },
        )
    summary = referrals.summary(ctx_factory("manager"), {"from": "2027-01-01", "to": "2027-02-01"})
    assert (summary["referrals"], summary["pending"], summary["rewards_issued_cents"]) == (1, 1, 0)
    first = lockers_waitlist.join_waitlist(
        ctx_factory("operator"),
        {
            "holder_name": "First",
            "size": "large",
            "zone": "north",
            "joined_at": "2027-01-01T09:00:00Z",
        },
    )
    second = lockers_waitlist.join_waitlist(
        ctx_factory("operator"),
        {
            "holder_name": "Second",
            "size": "large",
            "zone": "north",
            "joined_at": "2027-01-01T09:00:00Z",
        },
    )
    # Same joined_at: the earlier row queues first, as the scan ordered.
    assert (
        lockers_waitlist.queue_position(store, store.get("locker_waitlist", int(first["id"]))) == 1
    )
    assert (
        lockers_waitlist.queue_position(store, store.get("locker_waitlist", int(second["id"]))) == 2
    )
    locker = lockers.add_locker(
        ctx_factory("manager"), {"label": "N-01", "size": "large", "zone": "north"}
    )
    offered = lockers_waitlist.offer_locker(
        ctx_factory("operator"), {"locker_id": str(locker["id"]), "at": "2027-01-03T09:00:00Z"}
    )
    assert offered["id"] == first["id"]
    swept = lockers_waitlist.expire_offers(ctx_factory("operator"), {"at": "2027-01-05T09:00:01Z"})
    assert swept["expired_ids"] == [first["id"]]
    with pytest.raises(ConflictError, match="no longer live"):
        lockers_waitlist.queue_position(store, store.get("locker_waitlist", int(first["id"])))
