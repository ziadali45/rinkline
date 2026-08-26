"""Lost property: deadlines, claims, disposal, search.

Split from the grouped members suite so each slice reads in
its own file; assertions are unchanged.
"""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import (
    lostproperty,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _lost_item(
    store: Store, description: str, category: str, found_at: str, location: str = "skate desk"
) -> Record:
    return store.create(
        "lost_items",
        {
            "description": description,
            "category": category,
            "found_at": found_at,
            "found_location": location,
            "finder_name": "operator-one",
        },
    )


def test_lost_property_deadlines_by_category_and_id_claims(ctx_factory: Ctx, store: Store) -> None:
    assert (
        lostproperty.claim_deadline("documents", "2027-01-01T09:00:00Z") == "2027-01-31T09:00:00Z"
    )
    assert (
        lostproperty.claim_deadline("electronics", "2027-01-01T09:00:00Z") == "2027-03-02T09:00:00Z"
    )
    assert lostproperty.claim_deadline("clothing", "2027-01-01T09:00:00Z") == "2027-04-01T09:00:00Z"
    phone = _lost_item(
        store, "black smartphone with cracked screen", "electronics", "2027-01-01T09:00:00Z"
    )
    assert phone["claim_deadline"] == "2027-03-02T09:00:00Z"
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="require verified ID"):
        lostproperty.claim(
            ctx,
            {
                "id": str(phone["id"]),
                "claimant_name": "Pete Phone",
                "claimed_at": "2027-01-10T09:00:00Z",
                "id_verified": "false",
            },
        )
    claimed = lostproperty.claim(
        ctx,
        {
            "id": str(phone["id"]),
            "claimant_name": "Pete Phone",
            "claimed_at": "2027-01-10T10:00:00Z",
            "id_verified": "true",
        },
    )
    assert claimed["status"] == "claimed"
    assert claimed["attempts"] == 2  # the refused attempt is on record too
    outcomes = [row["outcome"] for row in store.list("lost_claim_attempts", order="attempted_at")]
    assert outcomes == ["refused_id", "accepted"]
    with pytest.raises(ConflictError, match="already claimed"):
        lostproperty.claim(
            ctx,
            {
                "id": str(phone["id"]),
                "claimant_name": "Second Pete",
                "claimed_at": "2027-01-11T09:00:00Z",
                "id_verified": "true",
            },
        )
    outcomes = [row["outcome"] for row in store.list("lost_claim_attempts", order="attempted_at")]
    assert outcomes[-1] == "refused_status"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lost attempts")
    require_permission(ctx_factory("viewer").actor, "lost bins")


def test_lost_property_deadline_claim_disposal_routes_and_search(
    ctx_factory: Ctx, store: Store
) -> None:
    scarf = _lost_item(store, "red wool scarf", "clothing", "2027-01-01T09:00:00Z")
    glove = _lost_item(store, "black hockey glove", "clothing", "2027-01-02T09:00:00Z")
    passport = _lost_item(
        store, "blue passport booklet", "documents", "2027-01-01T09:00:00Z", "rink office"
    )
    ctx = ctx_factory("operator")
    manager = ctx_factory("manager")
    with pytest.raises(ConflictError, match="claim deadline"):
        lostproperty.claim(
            ctx,
            {
                "id": str(scarf["id"]),
                "claimant_name": "Sue Scarf",
                "claimed_at": "2027-04-02T09:00:00Z",
                "id_verified": "false",
            },
        )
    with pytest.raises(ConflictError, match="must be kept until"):
        lostproperty.dispose(manager, {"id": str(scarf["id"]), "at": "2027-04-01T09:00:00Z"})
    donated = lostproperty.dispose(manager, {"id": str(scarf["id"]), "at": "2027-04-02T09:00:00Z"})
    assert donated["status"] == "donated"
    assert donated["disposal_route"] == "donated"
    disposed = lostproperty.dispose(
        manager, {"id": str(passport["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    assert disposed["disposal_route"] == "disposed"
    # Category word scores 3, description words 2 each, location 1.
    assert lostproperty.match_score(glove, ["clothing", "black", "glove", "desk"]) == 8
    found = lostproperty.search(ctx, {"query": "black glove"})
    assert [row["id"] for row in found] == [glove["id"]]
    assert found[0]["match_score"] == 4
    with pytest.raises(ValidationError, match="at least 3 characters"):
        lostproperty.search(ctx, {"query": "a b"})
    ageing = lostproperty.ageing(manager, {"at": "2027-03-27T09:00:00Z"})
    assert ageing["stored"] == 1
    assert ageing["buckets"]["due_within_7_days"] == 1
    sweep = lostproperty.sweep(ctx, {"at": "2027-04-03T09:00:00Z"})
    assert [row["id"] for row in sweep] == [glove["id"]]
    assert sweep[0]["disposal_route"] == "donated"


def test_lost_property_transfer_bins_donations_summary(ctx_factory: Ctx, store: Store) -> None:
    glove = _lost_item(store, "black hockey glove", "clothing", "2027-01-02T09:00:00Z")
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="already is"):
        lostproperty.transfer(
            ctx,
            {
                "id": str(glove["id"]),
                "to_location": "Skate Desk",
                "transferred_at": "2027-01-03T09:00:00Z",
            },
        )
    moved = lostproperty.transfer(
        ctx,
        {
            "id": str(glove["id"]),
            "to_location": "storage cage",
            "transferred_at": "2027-01-03T09:00:00Z",
            "reason": "weekly clear",
        },
    )
    assert moved["from_location"] == "skate desk"
    assert moved["transferred_by"] == "operator-one"
    assert store.get("lost_items", int(glove["id"]))["found_location"] == "storage cage"
    storage_bin = store.create(
        "lost_storage_bins", {"code": "BIN-1", "location": "storage cage", "capacity_items": 10}
    )
    bid = int(storage_bin["id"])
    full = lostproperty.audit_bin(store, bid, datetime(2027, 1, 10, tzinfo=UTC), 10)
    assert full["status"] == "full"
    assert full["places_left"] == 0
    roomy = lostproperty.audit_bin(store, bid, datetime(2027, 1, 17, tzinfo=UTC), 4)
    assert roomy["status"] == "active"
    assert roomy["places_left"] == 6
    assert roomy["last_audited_at"] == "2027-01-17T00:00:00Z"
    batch = lostproperty.prepare_donation(
        store, "Warm Clothes Charity", "2027-01-20T09:00:00Z", 25, "clothing", "manager-one"
    )
    with pytest.raises(ValidationError, match="receipt reference"):
        lostproperty.collect_donation(store, int(batch["id"]), "2027-01-20T10:00:00Z", "  ")
    collected = lostproperty.collect_donation(
        store, int(batch["id"]), "2027-01-20T10:00:00Z", "RCPT-77"
    )
    assert collected["status"] == "collected"
    assert collected["receipt_ref"] == "RCPT-77"
    with pytest.raises(ConflictError, match="is collected"):
        lostproperty.collect_donation(store, int(batch["id"]), "2027-01-21T09:00:00Z", "RCPT-78")
    summary = lostproperty.lost_summary(store, datetime(2027, 4, 3, tzinfo=UTC))
    assert summary["items"] == 1
    assert summary["past_deadline_stored"] == 1
    assert summary["bins_full"] == 0
    assert summary["items_donated_in_batches"] == 25


def test_search_scores_only_sql_candidates_identically(ctx_factory: Ctx, store: Store) -> None:
    ctx = ctx_factory("operator")
    assert lostproperty.search(ctx, {"query": "glove"}) == []
    gloves = _lost_item(store, "pair of gloves", "clothing", "2027-01-01T09:00:00Z")
    glove = _lost_item(store, "black hockey glove", "clothing", "2027-01-02T09:00:00Z")
    scarf = _lost_item(store, "red wool scarf", "clothing", "2027-01-03T09:00:00Z", "rink office")
    phone = _lost_item(store, "black smartphone", "electronics", "2027-01-04T09:00:00Z")
    # Description words score 2: glove 4 (black+glove), phone 2.
    # "gloves" is only a substring candidate and scores 0.
    found = lostproperty.search(ctx, {"query": "black glove"})
    assert [(row["id"], row["match_score"]) for row in found] == [
        (glove["id"], 4),
        (phone["id"], 2),
    ]
    # A repeated query word scores repeatedly, as before.
    repeated = lostproperty.search(ctx, {"query": "glove glove"})
    assert [(row["id"], row["match_score"]) for row in repeated] == [(glove["id"], 4)]
    # Category word scores 3; ties break by found_at, oldest first.
    by_category = lostproperty.search(ctx, {"query": "clothing"})
    assert [row["id"] for row in by_category] == [gloves["id"], glove["id"], scarf["id"]]
    assert {row["match_score"] for row in by_category} == {3}
    # Location word scores 1, and the category filter still binds.
    by_location = lostproperty.search(ctx, {"query": "desk"})
    assert [row["id"] for row in by_location] == [gloves["id"], glove["id"], phone["id"]]
    filtered = lostproperty.search(ctx, {"query": "black", "category": "clothing"})
    assert [row["id"] for row in filtered] == [glove["id"]]
    assert lostproperty.search(ctx, {"query": "zebra"}) == []
    # A claimed item leaves the stored candidate set entirely.
    store.transition("lost_items", int(phone["id"]), "claimed")
    assert [row["id"] for row in lostproperty.search(ctx, {"query": "black"})] == [glove["id"]]


def test_ageing_buckets_counted_in_sql_at_boundaries(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    assert lostproperty.ageing(manager, {"at": "2027-03-01T09:00:00Z"}) == {
        "at": "2027-03-01T09:00:00Z",
        "stored": 0,
        "buckets": {"overdue": 0, "due_within_7_days": 0, "due_within_30_days": 0, "later": 0},
        "by_category": {},
        "oldest_found_at": None,
    }
    # Documents keep 30 days, so found dates place deadlines exactly
    # on each bucket edge relative to 2027-03-01T09:00:00Z.
    for found_at in (
        "2027-01-29T09:00:00Z",  # deadline 2027-02-28: overdue
        "2027-01-30T08:59:59Z",  # deadline one second before: overdue
        "2027-01-30T09:00:00Z",  # deadline at the moment: due within 7
        "2027-02-06T09:00:00Z",  # deadline +7 days: due within 7
        "2027-02-07T09:00:00Z",  # deadline +8 days: due within 30
        "2027-03-01T09:00:00Z",  # deadline +30 days: due within 30
        "2027-03-02T09:00:00Z",  # deadline +31 days: later
    ):
        _lost_item(store, "passport booklet", "documents", found_at)
    claimed = _lost_item(store, "wool scarf", "clothing", "2027-01-01T09:00:00Z")
    store.transition("lost_items", int(claimed["id"]), "claimed")
    assert lostproperty.ageing(manager, {"at": "2027-03-01T09:00:00Z"}) == {
        "at": "2027-03-01T09:00:00Z",
        "stored": 7,
        "buckets": {"overdue": 2, "due_within_7_days": 2, "due_within_30_days": 2, "later": 1},
        "by_category": {"documents": 7},
        "oldest_found_at": "2027-01-29T09:00:00Z",
    }
