"""Service layer for cloakroom: specs, pure rules, domain logic.

Split from ``cloakroom`` so the declarative and transactional
half reads separately from the CLI wiring; ``cloakroom``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.cloakroom_domain import AUDIT_SPEC as AUDIT_SPEC
from rinkline.cloakroom_domain import CLAIM_SPEC as CLAIM_SPEC
from rinkline.cloakroom_domain import DISPOSAL_SPEC as DISPOSAL_SPEC
from rinkline.cloakroom_domain import FEE_CENTS as FEE_CENTS
from rinkline.cloakroom_domain import HOOK_CAPACITY as HOOK_CAPACITY
from rinkline.cloakroom_domain import ITEM_KINDS as ITEM_KINDS
from rinkline.cloakroom_domain import LOST_TICKET_FEE_CENTS as LOST_TICKET_FEE_CENTS
from rinkline.cloakroom_domain import MAX_WEIGHT_GRAMS as MAX_WEIGHT_GRAMS
from rinkline.cloakroom_domain import SPECS as SPECS
from rinkline.cloakroom_domain import TICKET_SPEC as TICKET_SPEC
from rinkline.cloakroom_domain import TICKET_STATUSES as TICKET_STATUSES
from rinkline.cloakroom_domain import UNCLAIMED_DAYS as UNCLAIMED_DAYS
from rinkline.cloakroom_domain import _check_audit as _check_audit
from rinkline.cloakroom_domain import _check_claim as _check_claim
from rinkline.cloakroom_domain import _check_disposal as _check_disposal
from rinkline.cloakroom_domain import _check_ticket as _check_ticket
from rinkline.cloakroom_domain import collection_fee_cents as collection_fee_cents
from rinkline.cloakroom_domain import fee_for as fee_for
from rinkline.cloakroom_domain import quote_storage as quote_storage
from rinkline.cloakroom_domain import unclaimed_at as unclaimed_at
from rinkline.dates import format_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store
from rinkline.units import grams_from_kg as grams_from_kg


def store_item(
    store: Store,
    tag_code: str,
    owner_name: str,
    owner_email: str,
    kind: str,
    items: int,
    weight_grams: int,
    description: str,
    stored_at: str,
    stored_by: str,
) -> Record:
    """Store property on a tag; the fee is computed, hooks counted."""
    row = store.add(
        "cloakroom_tickets",
        tag_code=tag_code,
        owner_name=owner_name,
        owner_email=owner_email,
        kind=kind,
        items=items,
        weight_grams=weight_grams,
        description=description,
        fee_cents=fee_for(kind, items),
        stored_at=stored_at,
        stored_by=stored_by,
    )
    row["unclaimed_at"] = unclaimed_at(stored_at)
    row["hooks_used"] = store.sum_field("cloakroom_tickets", "items", {"status": "stored"})
    return row


def collect_item(
    store: Store, ticket_id: int, claimed_at: str, claimant_name: str, lost_ticket: bool
) -> Record:
    """Collect property; a lost ticket needs the owner's own name.

    The claim row and the ticket transition commit together, and
    the paid amount is the computed fee, never caller arithmetic.
    """
    ticket = store.get_in("cloakroom_tickets", ticket_id, ("stored", "unclaimed"), "ticket")
    if lost_ticket and claimant_name.strip().lower() != str(ticket["owner_name"]).lower():
        raise ValidationError("a lost ticket is collected by the named owner only")
    paid = collection_fee_cents(str(ticket["kind"]), int(ticket["items"]), lost_ticket)
    with store.transaction():
        claim = store.add(
            "cloakroom_claims",
            ticket_id=ticket_id,
            claimed_at=claimed_at,
            claimant_name=claimant_name,
            lost_ticket=1 if lost_ticket else 0,
            paid_cents=paid,
        )
        store.transition("cloakroom_tickets", ticket_id, "collected")
    claim["tag_code"] = ticket["tag_code"]
    return claim


def sweep_unclaimed(store: Store, at: datetime) -> Record:
    """Mark stored property past its unclaimed date at an explicit date."""
    cutoff = format_ts(at - timedelta(days=UNCLAIMED_DAYS))
    rows = store.list_compared(
        "cloakroom_tickets",
        "stored_at",
        "<=",
        cutoff,
        where={"status": "stored"},
        order="stored_at",
    )
    with store.transaction():
        for row in rows:
            store.transition("cloakroom_tickets", int(row["id"]), "unclaimed")
    return {"marked_unclaimed": len(rows), "ticket_ids": [row["id"] for row in rows]}


def dispose_item(
    store: Store, ticket_id: int, disposed_at: str, method: str, handled_by: str
) -> Record:
    """Donate or dispose unclaimed property, ticket moving with it."""
    target = "donated" if method == "donated" else "disposed"
    with store.transaction():
        row = store.add(
            "cloakroom_disposals",
            ticket_id=ticket_id,
            disposed_at=disposed_at,
            method=method,
            handled_by=handled_by,
        )
        store.transition("cloakroom_tickets", ticket_id, target)
    return row


def record_audit(store: Store, audited_at: str, auditor_name: str, items_counted: int) -> Record:
    """Count the hooks against the register; verdict computed."""
    expected = store.sum_field("cloakroom_tickets", "items", {"status": "stored"})
    return store.add(
        "cloakroom_audits",
        audited_at=audited_at,
        auditor_name=auditor_name,
        items_counted=items_counted,
        items_expected=expected,
        passed=1 if items_counted == expected else 0,
    )


def owner_history(store: Store, owner_email: str) -> list[Record]:
    """One owner's tickets across visits, oldest storage first."""
    return store.list_lower("cloakroom_tickets", "owner_email", owner_email, order="stored_at")


def cloakroom_position(store: Store) -> Record:
    """Hooks, live tickets, unclaimed property, and fees taken."""
    return {
        "hook_capacity": HOOK_CAPACITY,
        "hooks_used": store.sum_field("cloakroom_tickets", "items", {"status": "stored"}),
        "tickets_by_status": store.group_counts(
            "cloakroom_tickets", "status", choices=TICKET_STATUSES
        ),
        "stored_by_kind": store.group_counts(
            "cloakroom_tickets", "kind", where={"status": "stored"}, choices=ITEM_KINDS
        ),
        "fees_taken_cents": store.sum_field(
            "cloakroom_claims", "paid_cents", {"status": "recorded"}
        ),
        "lost_tickets": store.count("cloakroom_claims", {"status": "recorded", "lost_ticket": 1}),
    }


def cloakroom_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Stored, collected, and disposed property over a window."""
    window = store.window(start, end)
    return {
        "stored": window.count("cloakroom_tickets", "stored_at"),
        "stored_by_kind": window.groups("cloakroom_tickets", "kind", ITEM_KINDS, "stored_at"),
        "claims": window.count("cloakroom_claims", "claimed_at", status="recorded"),
        "paid_cents": window.total(
            "cloakroom_claims", "paid_cents", "claimed_at", status="recorded"
        ),
        "disposals": window.count("cloakroom_disposals", "disposed_at", status="recorded"),
        "audits_passed": window.count(
            "cloakroom_audits", "audited_at", status="recorded", passed=1
        ),
        "unclaimed_live": store.count("cloakroom_tickets", {"status": "unclaimed"}),
    }
