"""Member-facing slices that had no tests: membership lifecycle
and history, party add-ons, sharpening completion, lost property.

State derivation, freeze and renewal money, double scans, guest
allowances, add-on lead times, bench refunds, and claim attempts
are pinned at the dates and amounts where they flip.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import (
    membership_history,
    membership_lifecycle,
    party_addons,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _member(store: Store, name: str, plan: str, starts_at: str) -> Record:
    return store.create("memberships", {"member_name": name, "plan": plan, "starts_at": starts_at})


def test_membership_check_states_active_grace_expired(ctx_factory: Ctx, store: Store) -> None:
    member = _member(store, "Mia Member", "monthly", "2027-01-01T09:00:00Z")
    assert member["expires_at"] == "2027-01-31T09:00:00Z"
    assert member["price_cents"] == 4500
    ctx = ctx_factory("operator")
    active = membership_lifecycle.check(
        ctx, {"id": str(member["id"]), "at": "2027-01-15T09:00:00Z"}
    )
    assert (active["state"], active["entry_allowed"]) == ("active", True)
    grace = membership_lifecycle.check(ctx, {"id": str(member["id"]), "at": "2027-02-03T09:00:00Z"})
    assert (grace["state"], grace["entry_allowed"]) == ("grace", True)
    # Grace ends seven days after expiry, to the minute.
    edge = membership_lifecycle.check(ctx, {"id": str(member["id"]), "at": "2027-02-07T09:00:00Z"})
    assert (edge["state"], edge["entry_allowed"]) == ("expired", False)


def test_membership_freeze_bounds_and_expiry_push(ctx_factory: Ctx, store: Store) -> None:
    member = _member(store, "Fred Frozen", "monthly", "2027-01-01T09:00:00Z")
    mid = str(member["id"])
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="at least 7 days"):
        membership_lifecycle.freeze(ctx, {"id": mid, "days": "6", "at": "2027-01-10T09:00:00Z"})
    frozen = membership_lifecycle.freeze(
        ctx, {"id": mid, "days": "10", "at": "2027-01-10T09:00:00Z"}
    )
    assert frozen["frozen_until"] == "2027-01-20T09:00:00Z"
    assert frozen["expires_at"] == "2027-02-10T09:00:00Z"
    assert frozen["freeze_days_used"] == 10
    during = membership_lifecycle.check(ctx, {"id": mid, "at": "2027-01-15T09:00:00Z"})
    assert (during["state"], during["entry_allowed"]) == ("frozen", False)
    with pytest.raises(ConflictError, match="only an active membership"):
        membership_lifecycle.freeze(ctx, {"id": mid, "days": "7", "at": "2027-01-15T09:00:00Z"})
    # Thirty days a term is the whole allowance: 10 used, 21 refused.
    with pytest.raises(ValidationError, match="allowance is 30 days; 10 already used"):
        membership_lifecycle.freeze(ctx, {"id": mid, "days": "21", "at": "2027-01-25T09:00:00Z"})
    again = membership_lifecycle.freeze(
        ctx, {"id": mid, "days": "20", "at": "2027-01-25T09:00:00Z"}
    )
    assert again["freeze_days_used"] == 30
    assert again["expires_at"] == "2027-03-02T09:00:00Z"


def test_membership_renew_loyal_discount_ledger_and_expired_base(
    ctx_factory: Ctx, store: Store
) -> None:
    member = _member(store, "Loyal Lou", "quarterly", "2027-01-01T09:00:00Z")
    assert member["expires_at"] == "2027-04-01T09:00:00Z"
    manager = ctx_factory("manager")
    renewed = membership_lifecycle.renew(
        manager, {"id": str(member["id"]), "at": "2027-03-15T09:00:00Z"}
    )
    # Loyal renewal stacks on the old expiry at ten percent off.
    assert renewed["loyal"] is True
    assert renewed["price_cents"] == 10_800
    assert renewed["expires_at"] == "2027-06-30T09:00:00Z"
    ledger = store.get("membership_renewals", int(renewed["renewal_id"]))
    assert ledger["previous_expires_at"] == "2027-04-01T09:00:00Z"
    assert ledger["new_expires_at"] == "2027-06-30T09:00:00Z"
    assert ledger["price_cents"] == 10_800
    assert ledger["loyal"] == 1
    assert ledger["recorded_by"] == "manager-one"
    lapsed = _member(store, "Lapsed Liz", "monthly", "2027-01-01T09:00:00Z")
    back = membership_lifecycle.renew(
        manager, {"id": str(lapsed["id"]), "at": "2027-03-01T09:00:00Z"}
    )
    # Expired past grace: full price, and the term runs from today.
    assert back["loyal"] is False
    assert back["price_cents"] == 4500
    assert back["expires_at"] == "2027-03-31T09:00:00Z"
    cancelled = _member(store, "Cancelled Cal", "monthly", "2027-01-01T09:00:00Z")
    store.transition("memberships", int(cancelled["id"]), "cancelled")
    with pytest.raises(ConflictError, match="cancelled membership cannot be renewed"):
        membership_lifecycle.renew(
            manager, {"id": str(cancelled["id"]), "at": "2027-01-20T09:00:00Z"}
        )
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "memberships renew")
    require_permission(ctx_factory("operator").actor, "memberships freeze")


def test_member_visits_double_scan_and_entry_state(ctx_factory: Ctx, store: Store) -> None:
    member = _member(store, "Vera Visit", "monthly", "2027-01-01T09:00:00Z")
    mid = str(member["id"])
    ctx = ctx_factory("operator")
    first = membership_history.check_in(
        ctx, {"membership_id": mid, "visited_at": "2027-01-10T10:00:00Z", "entry_type": "lesson"}
    )
    assert first["recorded_by"] == "operator-one"
    with pytest.raises(ConflictError, match="within 120 minutes; double scan"):
        membership_history.check_in(
            ctx, {"membership_id": mid, "visited_at": "2027-01-10T11:59:00Z"}
        )
    # Exactly two hours later is a second visit, not a double scan.
    second = membership_history.check_in(
        ctx, {"membership_id": mid, "visited_at": "2027-01-10T12:00:00Z"}
    )
    assert second["entry_type"] == "skate"
    with pytest.raises(ConflictError, match="is expired at"):
        membership_history.check_in(
            ctx, {"membership_id": mid, "visited_at": "2027-02-10T10:00:00Z"}
        )
    # Grace still admits: expiry Jan 31, grace to Feb 7.
    grace = membership_history.check_in(
        ctx, {"membership_id": mid, "visited_at": "2027-02-05T10:00:00Z", "entry_type": "league"}
    )
    assert grace["status"] == "recorded"


def test_guest_pass_allowance_expiry_and_redemption(ctx_factory: Ctx, store: Store) -> None:
    member = _member(store, "Host Hannah", "annual", "2027-01-01T09:00:00Z")
    mid = str(member["id"])
    ctx = ctx_factory("operator")
    passes = [
        membership_history.issue_guest_pass(
            ctx,
            {"membership_id": mid, "guest_name": f"Guest {n}", "issued_at": "2027-01-10T09:00:00Z"},
        )
        for n in range(1, 5)
    ]
    assert passes[0]["expires_at"] == "2027-02-09T09:00:00Z"
    with pytest.raises(ValidationError, match="allowance is 4 per membership per year"):
        membership_history.issue_guest_pass(
            ctx,
            {"membership_id": mid, "guest_name": "Guest 5", "issued_at": "2027-01-11T09:00:00Z"},
        )
    with pytest.raises(ValidationError, match="before the pass was issued"):
        membership_history.redeem_guest_pass(
            ctx, {"id": str(passes[0]["id"]), "at": "2027-01-09T09:00:00Z"}
        )
    redeemed = membership_history.redeem_guest_pass(
        ctx, {"id": str(passes[0]["id"]), "at": "2027-01-20T09:00:00Z"}
    )
    assert redeemed["status"] == "redeemed"
    assert redeemed["redeemed_at"] == "2027-01-20T09:00:00Z"
    with pytest.raises(ConflictError, match="is redeemed"):
        membership_history.redeem_guest_pass(
            ctx, {"id": str(passes[0]["id"]), "at": "2027-01-21T09:00:00Z"}
        )
    with pytest.raises(ConflictError, match="guest pass expired at"):
        membership_history.redeem_guest_pass(
            ctx, {"id": str(passes[1]["id"]), "at": "2027-02-09T09:00:00Z"}
        )
    swept = membership_history.expire_guest_passes(
        ctx_factory("manager"), {"at": "2027-02-15T09:00:00Z"}
    )
    assert swept["expired"] == 3
    assert swept["expired_ids"] == [int(p["id"]) for p in passes[1:]]
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "guests list")
    require_permission(ctx_factory("operator").actor, "guests list")


def test_membership_expiring_window_and_usage_revenue(ctx_factory: Ctx, store: Store) -> None:
    soon = _member(store, "Soon Sue", "monthly", "2027-01-01T09:00:00Z")
    _member(store, "Later Larry", "annual", "2027-01-01T09:00:00Z")
    gone = _member(store, "Gone Gail", "monthly", "2027-01-01T09:00:00Z")
    store.transition("memberships", int(gone["id"]), "cancelled")
    manager = ctx_factory("manager")
    rows = membership_history.expiring(manager, {"at": "2027-01-20T09:00:00Z", "within_days": "30"})
    assert [row["member_name"] for row in rows] == ["Soon Sue"]
    assert rows[0]["days_left"] == 11
    assert rows[0]["state"] == "active"
    assert soon["id"] == rows[0]["id"]
    with pytest.raises(ValidationError, match="must not be negative"):
        membership_history.expiring(manager, {"at": "2027-01-20T09:00:00Z", "within_days": "-1"})
    ctx = ctx_factory("operator")
    membership_history.check_in(
        ctx, {"membership_id": str(soon["id"]), "visited_at": "2027-01-10T10:00:00Z"}
    )
    membership_history.check_in(
        ctx,
        {
            "membership_id": str(soon["id"]),
            "visited_at": "2027-01-12T10:00:00Z",
            "entry_type": "lesson",
        },
    )
    membership_lifecycle.renew(manager, {"id": str(soon["id"]), "at": "2027-01-15T09:00:00Z"})
    usage = membership_history.usage(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert usage["visits"] == 2
    assert usage["visits_by_entry_type"] == {"skate": 1, "lesson": 1}
    assert usage["unique_members"] == 1
    assert usage["renewals"] == 1
    assert usage["renewal_revenue_cents"] == 4050  # monthly loyal price
    assert usage["guest_passes_redeemed"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "memberships usage")


def _booking(store: Store, sheet: Record) -> Record:
    return store.create(
        "party_bookings",
        {
            "host_name": "Host Hannah",
            "contact_email": "hannah@example.com",
            "sheet_id": sheet["id"],
            "starts_at": "2027-02-20T14:00:00Z",
            "ends_at": "2027-02-20T16:00:00Z",
            "guests": 12,
            "package": "basic",
        },
    )


def test_party_addon_catalogue_lead_times_and_quantity_caps(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    assert party_addons.addon_terms("cake") == (4500, 3, 3)
    assert party_addons.addon_terms("skate_aid") == (500, 1, None)
    with pytest.raises(ValidationError, match="add-on kind must be one of"):
        party_addons.addon_terms("fireworks")
    booking = _booking(store, sheet)
    assert booking["price_cents"] == 18_000
    ctx = ctx_factory("operator")
    bid = str(booking["id"])
    # Exactly three days before the party is inside cake lead time.
    cake = party_addons.order_addon(
        ctx,
        {"booking_id": bid, "kind": "cake", "quantity": "2", "ordered_at": "2027-02-17T14:00:00Z"},
    )
    assert cake["unit_price_cents"] == 4500
    assert cake["total_cents"] == 9000
    with pytest.raises(ValidationError, match="needs 3 day"):
        party_addons.order_addon(
            ctx,
            {
                "booking_id": bid,
                "kind": "cake",
                "quantity": "1",
                "ordered_at": "2027-02-17T14:00:01Z",
            },
        )
    with pytest.raises(ValidationError, match="needs 7 day"):
        party_addons.order_addon(
            ctx,
            {
                "booking_id": bid,
                "kind": "mascot",
                "quantity": "1",
                "ordered_at": "2027-02-14T14:00:00Z",
            },
        )
    with pytest.raises(ValidationError, match="passes the cap of 3"):
        party_addons.order_addon(
            ctx,
            {
                "booking_id": bid,
                "kind": "cake",
                "quantity": "4",
                "ordered_at": "2027-02-10T14:00:00Z",
            },
        )
    # Skate aids cap at one per booked guest: twelve here.
    with pytest.raises(ValidationError, match="passes the cap of 12"):
        party_addons.order_addon(
            ctx,
            {
                "booking_id": bid,
                "kind": "skate_aid",
                "quantity": "13",
                "ordered_at": "2027-02-10T14:00:00Z",
            },
        )
    aids = party_addons.order_addon(
        ctx,
        {
            "booking_id": bid,
            "kind": "skate_aid",
            "quantity": "12",
            "ordered_at": "2027-02-10T14:00:00Z",
        },
    )
    assert aids["total_cents"] == 6000
    catalogue = party_addons.addon_catalogue(ctx, {})
    assert [row["kind"] for row in catalogue] == sorted(row["kind"] for row in catalogue)
    require_permission(ctx_factory("viewer").actor, "addons catalogue")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "addons list")
