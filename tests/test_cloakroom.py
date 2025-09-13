"""Cloakroom: tags, fees, lost tickets, unclaimed disposal."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import cloakroom as cr
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _store_item(
    store: Store,
    tag: str = "T-1",
    kind: str = "coat",
    items: int = 1,
    owner: str = "Owner Olga",
    stored_at: str = "2027-01-05T18:00:00Z",
    description: str = "",
) -> Record:
    return cr.store_item(
        store,
        tag,
        owner,
        "olga@example.org",
        kind,
        items,
        2_000,
        description,
        stored_at,
        "operator-one",
    )


def test_fee_table_and_collection_money() -> None:
    assert cr.fee_for("coat", 1) == 300
    assert cr.fee_for("skates", 2) == 1_000
    assert cr.collection_fee_cents("coat", 1, False) == 300
    assert cr.collection_fee_cents("coat", 1, True) == 1_300
    quote = cr.quote_storage("valuables", 1, True)
    assert quote["fee_cents"] == 800
    assert quote["collection_cents"] == 1_800
    with pytest.raises(ValidationError, match="kind must be one of"):
        cr.fee_for("car", 1)


def test_grams_and_unclaimed_date_exact() -> None:
    assert cr.grams_from_kg(Decimal("2.5")) == 2_500
    with pytest.raises(ValidationError, match="whole number of grams"):
        cr.grams_from_kg(Decimal("0.0001"))
    assert cr.unclaimed_at("2027-01-05T18:00:00Z") == "2027-02-04T18:00:00Z"


def test_store_and_collect_exact_fee(store: Store) -> None:
    ticket = _store_item(store, kind="bag", items=2)
    assert ticket["fee_cents"] == 800
    assert ticket["hooks_used"] == 2
    assert ticket["unclaimed_at"] == "2027-02-04T18:00:00Z"
    claim = cr.collect_item(store, int(ticket["id"]), "2027-01-05T21:00:00Z", "Owner Olga", False)
    assert claim["paid_cents"] == 800
    assert store.get("cloakroom_tickets", int(ticket["id"]))["status"] == "collected"
    with pytest.raises(ConflictError, match="is collected"):
        cr.collect_item(store, int(ticket["id"]), "2027-01-05T22:00:00Z", "Owner Olga", False)


def test_one_live_ticket_per_tag(store: Store) -> None:
    _store_item(store)
    with pytest.raises(ConflictError, match="already on a stored item"):
        _store_item(store, owner="Other Ola")
    ticket = store.list("cloakroom_tickets")[0]
    cr.collect_item(store, int(ticket["id"]), "2027-01-05T21:00:00Z", "Owner Olga", False)
    again = _store_item(store, owner="Other Ola")
    assert again["tag_code"] == "T-1"


def test_valuables_need_description(store: Store) -> None:
    with pytest.raises(ValidationError, match="valuables need a description"):
        _store_item(store, kind="valuables")
    ticket = _store_item(store, kind="valuables", description="Blue passport wallet")
    assert ticket["fee_cents"] == 800


def test_lost_ticket_owner_only_and_fee(store: Store) -> None:
    ticket = _store_item(store)
    with pytest.raises(ValidationError, match="named owner only"):
        cr.collect_item(store, int(ticket["id"]), "2027-01-05T21:00:00Z", "Stranger Sam", True)
    claim = cr.collect_item(store, int(ticket["id"]), "2027-01-05T21:00:00Z", "owner olga", True)
    assert claim["paid_cents"] == 1_300
    assert claim["lost_ticket"] == 1


def test_sweep_and_dispose_unclaimed(store: Store) -> None:
    old = _store_item(store, tag="T-old", stored_at="2027-01-01T18:00:00Z")
    fresh = _store_item(store, tag="T-new", stored_at="2027-01-20T18:00:00Z")
    with pytest.raises(ConflictError, match="not unclaimed"):
        cr.dispose_item(store, int(old["id"]), "2027-01-15T09:00:00Z", "donated", "manager-one")
    swept = cr.sweep_unclaimed(store, datetime(2027, 2, 5, tzinfo=UTC))
    assert swept["marked_unclaimed"] == 1
    assert swept["ticket_ids"] == [old["id"]]
    assert store.get("cloakroom_tickets", int(fresh["id"]))["status"] == "stored"
    disposal = cr.dispose_item(
        store, int(old["id"]), "2027-02-06T09:00:00Z", "donated", "manager-one"
    )
    assert disposal["method"] == "donated"
    assert store.get("cloakroom_tickets", int(old["id"]))["status"] == "donated"


def test_audit_counts_hooks_against_register(store: Store) -> None:
    _store_item(store, items=3)
    _store_item(store, tag="T-2", kind="bag", items=2)
    good = cr.record_audit(store, "2027-01-05T22:00:00Z", "operator-one", 5)
    assert good["passed"] == 1
    assert good["items_expected"] == 5
    short = cr.record_audit(store, "2027-01-05T22:05:00Z", "operator-one", 4)
    assert short["passed"] == 0


def test_owner_history_case_insensitive(store: Store) -> None:
    _store_item(store)
    _store_item(store, tag="T-2", kind="bag")
    history = cr.owner_history(store, "OLGA@example.org")
    assert [row["tag_code"] for row in history] == ["T-1", "T-2"]


def test_position_and_summary_exact(store: Store) -> None:
    ticket = _store_item(store, kind="skates", items=2)
    _store_item(store, tag="T-2")
    cr.collect_item(store, int(ticket["id"]), "2027-01-05T21:00:00Z", "Owner Olga", False)
    position = cr.cloakroom_position(store)
    assert position["hooks_used"] == 1
    assert position["fees_taken_cents"] == 1_000
    assert position["tickets_by_status"]["collected"] == 1
    summary = cr.cloakroom_summary(store, JAN, MAR)
    assert summary["stored"] == 2
    assert summary["claims"] == 1
    assert summary["paid_cents"] == 1_000


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "cloakroom quote")
    require_permission(ctx_factory("operator").actor, "cloakroom collect")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "cloakroom tickets")
    require_permission(ctx_factory("manager").actor, "cloakroom summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    operator = ctx_factory("operator")
    catalogue = cr.catalogue(ctx_factory("viewer"), {})
    assert catalogue["hook_capacity"] == 240
    ticket = cr.store(
        operator,
        {
            "tag_code": "T-9",
            "owner_name": "Owner Olga",
            "owner_email": "olga@example.org",
            "kind": "helmet",
            "items": "1",
            "weight_grams": "600",
            "stored_at": "2027-01-05T18:00:00Z",
        },
    )
    assert ticket["fee_cents"] == 250
    assert ticket["stored_by"] == "operator-one"
    audit = cr.audit(operator, {"audited_at": "2027-01-05T22:00:00Z", "items_counted": "1"})
    assert audit["passed"] == 1
    claim = cr.collect(
        operator,
        {
            "id": str(ticket["id"]),
            "claimed_at": "2027-01-05T21:00:00Z",
            "claimant_name": "Owner Olga",
            "lost_ticket": "false",
        },
    )
    assert claim["paid_cents"] == 250
    tickets = cr.tickets(ctx_factory("manager"), {"status": "collected"})
    assert [row["tag_code"] for row in tickets] == ["T-9"]


def test_hook_capacity_refused_in_transaction(store: Store) -> None:
    # Twenty tickets of twelve items fill the 240 hooks exactly.
    for index in range(20):
        _store_item(store, tag=f"T-{index}", items=12)
    position = cr.cloakroom_position(store)
    assert position["hooks_used"] == 240
    with pytest.raises(ConflictError, match="capacity is 240"):
        _store_item(store, tag="T-over")


def test_unclaimed_property_can_still_be_collected(store: Store) -> None:
    ticket = _store_item(store, stored_at="2027-01-01T18:00:00Z")
    cr.sweep_unclaimed(store, datetime(2027, 2, 5, tzinfo=UTC))
    claim = cr.collect_item(store, int(ticket["id"]), "2027-02-06T09:00:00Z", "Owner Olga", False)
    assert claim["paid_cents"] == 300
    assert store.get("cloakroom_tickets", int(ticket["id"]))["status"] == "collected"


def test_claim_before_storage_refused(store: Store) -> None:
    ticket = _store_item(store)
    with pytest.raises(ValidationError, match="cannot precede storage"):
        cr.collect_item(store, int(ticket["id"]), "2027-01-05T17:00:00Z", "Owner Olga", False)
    # The refused claim left no row and the ticket still stored.
    assert store.count("cloakroom_claims") == 0
    assert store.get("cloakroom_tickets", int(ticket["id"]))["status"] == "stored"
