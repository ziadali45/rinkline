"""Grant applications: share arithmetic, milestone caps, clawback.

The award is eligible cost times the funder share in basis
points, drawdown is capped per milestone, ineligible spend
categories are refused by name, and underspend claws back
the same share of what was not spent.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import grant_applications as grants
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
DEC = datetime(2027, 12, 31, tzinfo=UTC)


def _application(store: Store, project: str = "Plant renewal") -> Record:
    return grants.create_application(
        store,
        project,
        "energy_trust",
        "grants@energytrust.example",
        10_000_000,
        6_000,
        "2027-02-01T17:00:00Z",
        "2027-03-01T00:00:00Z",
        "2027-12-01T00:00:00Z",
    )


def _awarded(store: Store) -> Record:
    application = _application(store)
    aid = int(application["id"])
    grants.lodge_application(store, aid, "2027-01-20T10:00:00Z")
    return store.transition("grant_applications", aid, "awarded")


def _milestone(store: Store, application_id: int, cap_bp: int = 4_000) -> Record:
    return store.create(
        "grant_milestones",
        {
            "application_id": application_id,
            "label": "Compressors installed",
            "cap_basis_points": cap_bp,
            "evidence_due_at": "2027-06-01T00:00:00Z",
        },
    )


def test_award_and_match_arithmetic() -> None:
    assert grants.award_cents(10_000_000, 6_000) == 6_000_000
    assert grants.match_cents(10_000_000, 6_000) == 4_000_000
    assert grants.award_cents(999, 3_333) == 332
    assert grants.quote_share(10_000_000, 6_000)["award_cents"] == 6_000_000
    with pytest.raises(ValidationError, match="share_basis_points must be"):
        grants.award_cents(10_000_000, 400)
    with pytest.raises(ValidationError, match="must be positive"):
        grants.award_cents(0, 6_000)


def test_milestone_cap_arithmetic() -> None:
    assert grants.milestone_cap_cents(6_000_000, 4_000) == 2_400_000
    assert grants.milestone_cap_cents(6_000_000, 10_000) == 6_000_000
    with pytest.raises(ValidationError, match="1-10000"):
        grants.milestone_cap_cents(6_000_000, 0)


def test_clawback_on_underspend_only() -> None:
    assert grants.clawback_cents(10_000_000, 10_000_000, 6_000, 6_000_000) == 0
    assert grants.clawback_cents(10_000_000, 5_000_000, 6_000, 6_000_000) == 3_000_000
    assert grants.clawback_cents(10_000_000, 12_000_000, 6_000, 6_000_000) == 0
    assert grants.clawback_cents(10_000_000, 0, 6_000, 1_000_000) == 1_000_000


def test_application_award_derived_and_window_checked(store: Store) -> None:
    application = _application(store)
    assert application["award_cents"] == 6_000_000
    assert application["match_cents"] == 4_000_000
    assert application["status"] == "draft"
    with pytest.raises(ValidationError, match="before the grant ends"):
        grants.create_application(
            store,
            "Late project",
            "council",
            "grants@council.example",
            1_000_000,
            5_000,
            "2027-12-15T17:00:00Z",
            "2027-03-01T00:00:00Z",
            "2027-12-01T00:00:00Z",
        )


def test_lodging_after_funder_deadline_refused(store: Store) -> None:
    application = _application(store)
    with pytest.raises(ConflictError, match="funder deadline was"):
        grants.lodge_application(store, int(application["id"]), "2027-02-02T09:00:00Z")
    lodged = grants.lodge_application(store, int(application["id"]), "2027-02-01T17:00:00Z")
    assert lodged["status"] == "lodged"
    assert lodged["lodged_at"] == "2027-02-01T17:00:00Z"


def test_milestone_caps_cannot_pass_the_award(store: Store) -> None:
    application = _awarded(store)
    aid = int(application["id"])
    _milestone(store, aid, 6_000)
    with pytest.raises(ConflictError, match="over the whole award"):
        _milestone(store, aid, 4_001)
    second = store.create(
        "grant_milestones",
        {
            "application_id": aid,
            "label": "Commissioning",
            "cap_basis_points": 4_000,
            "evidence_due_at": "2027-09-01T00:00:00Z",
        },
    )
    assert second["status"] == "pending"
    with pytest.raises(ConflictError, match="outside the grant window"):
        store.create(
            "grant_milestones",
            {
                "application_id": aid,
                "label": "Too late",
                "cap_basis_points": 1,
                "evidence_due_at": "2028-01-01T00:00:00Z",
            },
        )


def test_claim_needs_evidence_date_and_respects_cap(store: Store) -> None:
    application = _awarded(store)
    milestone = _milestone(store, int(application["id"]))
    mid = int(milestone["id"])
    with pytest.raises(ConflictError):
        grants.claim_milestone(store, mid, "2027-06-02T09:00:00Z", 100_000, "manager-one")
    store.transition("grant_milestones", mid, "evidenced")
    with pytest.raises(ConflictError, match="before its evidence date"):
        grants.claim_milestone(store, mid, "2027-05-01T09:00:00Z", 100_000, "manager-one")
    claim = grants.claim_milestone(store, mid, "2027-06-02T09:00:00Z", 2_000_000, "manager-one")
    assert claim["milestone_cap_cents"] == 2_400_000
    assert claim["milestone_remaining_cents"] == 400_000
    with pytest.raises(ConflictError, match="over the milestone cap"):
        grants.claim_milestone(store, mid, "2027-06-03T09:00:00Z", 400_001, "manager-one")
    final = grants.claim_milestone(store, mid, "2027-06-03T09:00:00Z", 400_000, "manager-one")
    assert final["milestone_remaining_cents"] == 0
    assert store.get("grant_milestones", mid)["status"] == "claimed"


def test_ineligible_spend_refused_by_name(store: Store) -> None:
    application = _awarded(store)
    aid = int(application["id"])
    spend = grants.record_spend(
        store, aid, "2027-04-01T09:00:00Z", "plant", "Compressors Ltd", 3_000_000
    )
    assert spend["spent_total_cents"] == 3_000_000
    with pytest.raises(ValidationError, match="ineligible"):
        grants.record_spend(
            store, aid, "2027-04-02T09:00:00Z", "hospitality", "Catering Co", 50_000
        )
    with pytest.raises(ConflictError, match="outside the grant window"):
        grants.record_spend(store, aid, "2028-01-05T09:00:00Z", "plant", "Compressors Ltd", 50_000)


def test_position_and_close_out_clawback(store: Store) -> None:
    application = _awarded(store)
    aid = int(application["id"])
    milestone = _milestone(store, aid, 10_000)
    mid = int(milestone["id"])
    store.transition("grant_milestones", mid, "evidenced")
    grants.claim_milestone(store, mid, "2027-06-02T09:00:00Z", 6_000_000, "manager-one")
    grants.record_spend(store, aid, "2027-04-01T09:00:00Z", "plant", "Compressors Ltd", 5_000_000)
    position = grants.grant_position(store, aid)
    assert position["drawn_cents"] == 6_000_000
    assert position["undrawn_cents"] == 0
    assert position["spent_cents"] == 5_000_000
    assert position["unspent_eligible_cents"] == 5_000_000
    assert position["clawback_cents"] == 3_000_000
    closed = grants.close_out(store, aid, "2027-12-01T09:00:00Z")
    assert closed["status"] == "closed"
    assert closed["clawback_cents"] == 3_000_000


def test_summary_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    application = _awarded(store)
    aid = int(application["id"])
    grants.record_spend(store, aid, "2027-04-01T09:00:00Z", "energy", "Solar Co", 1_000_000)
    summary = grants.grant_summary(store, JAN, DEC)
    assert summary["applications"] == 1
    assert summary["award_cents"] == 6_000_000
    assert summary["spent_cents"] == 1_000_000
    assert summary["spend_by_category"]["energy"] == 1_000_000
    require_permission(ctx_factory("viewer").actor, "grants quote")
    require_permission(ctx_factory("operator").actor, "grants spend")
    for command in ("grants applications", "grants claim", "grants close"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_stale_milestones_state_undrawn_cap(store: Store) -> None:
    application = _awarded(store)
    milestone = _milestone(store, int(application["id"]))
    store.transition("grant_milestones", int(milestone["id"]), "evidenced")
    assert grants.stale_milestones(store, datetime(2027, 5, 1, tzinfo=UTC)) == []
    stale = grants.stale_milestones(store, datetime(2027, 7, 1, tzinfo=UTC))
    assert len(stale) == 1
    assert stale[0]["project_name"] == "Plant renewal"
    assert stale[0]["days_stale"] == 30
    assert stale[0]["undrawn_cents"] == 2_400_000


def test_funder_position_aggregates_applications(store: Store) -> None:
    application = _awarded(store)
    grants.record_spend(
        store,
        int(application["id"]),
        "2027-04-01T09:00:00Z",
        "plant",
        "Compressors Ltd",
        5_000_000,
    )
    position = grants.funder_position(store, "energy_trust")
    assert position["applications"] == 1
    assert position["award_cents"] == 6_000_000
    assert position["spent_cents"] == 5_000_000
    assert position["clawback_cents"] == 0
    with pytest.raises(ValidationError, match="unknown funder"):
        grants.funder_position(store, "moon_fund")
