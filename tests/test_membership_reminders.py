"""Renewal reminders: discount ladder, cooldown, conversion."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import membership_reminders, memberships
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_member(ctx: Ctx, starts_at: str = "2027-01-01T09:00:00Z") -> Record:
    """Monthly member expiring 2027-01-31T09:00 when started Jan 1."""
    return memberships.add_membership(
        ctx("operator"),
        {"member_name": "Sam Skater", "plan": "monthly", "starts_at": starts_at},
    )


def send(ctx: Ctx, member: Record, sent_at: str) -> Record:
    return membership_reminders.send_reminder(
        ctx("operator"),
        {"membership_id": str(member["id"]), "sent_at": sent_at, "channel": "email"},
    )


def test_discount_ladder_exact() -> None:
    assert membership_reminders.discount_pct_for(30) == 0
    assert membership_reminders.discount_pct_for(15) == 0
    assert membership_reminders.discount_pct_for(14) == 5
    assert membership_reminders.discount_pct_for(8) == 5
    assert membership_reminders.discount_pct_for(7) == 10
    assert membership_reminders.discount_pct_for(0) == 10
    assert membership_reminders.discount_pct_for(-7) == 10
    assert membership_reminders.discount_pct_for(-8) == 15


def test_send_computes_discount_and_offer_expiry(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    assert member["expires_at"] == "2027-01-31T09:00:00Z"
    reminder = send(ctx_factory, member, "2027-01-25T09:00:00Z")
    assert reminder["discount_pct"] == 10
    assert reminder["offer_expires_at"] == "2027-02-08T09:00:00Z"
    assert reminder["recorded_by"] == "operator-one"
    assert reminder["member_name"] == "Sam Skater"


def test_reminder_window_and_cooldown(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    with pytest.raises(ValidationError, match="reminders open 30 days"):
        send(ctx_factory, member, "2026-12-20T09:00:00Z")
    send(ctx_factory, member, "2027-01-20T09:00:00Z")
    with pytest.raises(ConflictError, match="cooldown is 7 days"):
        send(ctx_factory, member, "2027-01-24T09:00:00Z")
    later = send(ctx_factory, member, "2027-01-28T09:00:00Z")
    assert later["discount_pct"] == 10
    with pytest.raises(ValidationError, match="win-back window closed"):
        send(ctx_factory, member, "2027-05-01T09:00:00Z")


def test_due_list_skips_recently_reminded(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    due = membership_reminders.reminders_due(
        ctx_factory("manager"), {"at": "2027-01-20T09:00:00Z", "within_days": "14"}
    )
    assert [row["member_name"] for row in due] == ["Sam Skater"]
    assert due[0]["days_to_expiry"] == 11
    assert due[0]["discount_pct"] == 5
    assert due[0]["state"] == "active"
    send(ctx_factory, member, "2027-01-20T10:00:00Z")
    assert (
        membership_reminders.reminders_due(
            ctx_factory("manager"), {"at": "2027-01-21T09:00:00Z", "within_days": "14"}
        )
        == []
    )


def test_convert_prices_discount_exactly(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    reminder = send(ctx_factory, member, "2027-01-25T09:00:00Z")
    converted = membership_reminders.convert_reminder(
        ctx_factory("operator"), {"id": str(reminder["id"]), "at": "2027-01-30T09:00:00Z"}
    )
    assert converted["status"] == "converted"
    assert converted["renewal_price_cents"] == 4_050
    assert converted["saving_cents"] == 450
    assert converted["converted_at"] == "2027-01-30T09:00:00Z"


def test_expire_and_summary(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    reminder = send(ctx_factory, member, "2027-01-10T09:00:00Z")
    assert reminder["discount_pct"] == 0
    with pytest.raises(ConflictError, match="offer expired at"):
        membership_reminders.convert_reminder(
            ctx_factory("operator"), {"id": str(reminder["id"]), "at": "2027-02-01T09:00:00Z"}
        )
    swept = membership_reminders.expire_reminders(
        ctx_factory("manager"), {"at": "2027-02-01T09:00:00Z"}
    )
    assert swept["expired_ids"] == [reminder["id"]]
    summary = membership_reminders.reminder_summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["sent"] == 1
    assert summary["converted"] == 0
    assert summary["conversion_rate"] == 0.0
    assert summary["by_channel"] == {"email": {"sent": 1, "converted": 0}}
    assert not Actor(id=1, name="ola", role="operator").can("memberships reminders-due")
    assert Actor(id=2, name="mia", role="manager").can("memberships reminder-summary")
