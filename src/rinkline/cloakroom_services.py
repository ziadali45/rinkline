"""Service layer for cloakroom: specs, pure rules, domain logic.

Split from ``cloakroom`` so the declarative and transactional
half reads separately from the CLI wiring; ``cloakroom``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

ITEM_KINDS = ("coat", "bag", "helmet", "stick", "skates", "valuables", "other")
FEE_CENTS = {
    "coat": 300,
    "bag": 400,
    "helmet": 250,
    "stick": 250,
    "skates": 500,
    "valuables": 800,
    "other": 350,
}
HOOK_CAPACITY = 240
UNCLAIMED_DAYS = 30
LOST_TICKET_FEE_CENTS = 1_000
MAX_WEIGHT_GRAMS = 30_000
TICKET_STATUSES = ("stored", "collected", "unclaimed", "donated", "disposed")


def fee_for(kind: str, items: int) -> int:
    """Exact storage fee in cents for a kind and item count."""
    try:
        unit = FEE_CENTS[kind]
    except KeyError:
        raise ValidationError(f"kind must be one of {', '.join(ITEM_KINDS)}: {kind!r}") from None
    if items < 1:
        raise ValidationError("items must be positive")
    return unit * items


def unclaimed_at(stored_at: str) -> str:
    """Date stored property becomes unclaimed, exact days after."""
    return format_ts(parse_ts(stored_at, "stored_at") + timedelta(days=UNCLAIMED_DAYS))


def collection_fee_cents(kind: str, items: int, lost_ticket: bool) -> int:
    """What collection costs: storage fee plus lost-ticket fee."""
    return fee_for(kind, items) + (LOST_TICKET_FEE_CENTS if lost_ticket else 0)


def _check_ticket(store: Store, values: Record) -> None:
    expected = fee_for(str(values["kind"]), int(values["items"]))
    if int(values["fee_cents"]) != expected:
        raise ValidationError(f"fee_cents must be the computed {expected}")
    if int(values["weight_grams"]) > MAX_WEIGHT_GRAMS:
        raise ValidationError(f"one ticket carries at most {MAX_WEIGHT_GRAMS} grams")
    if values["kind"] == "valuables" and not str(values.get("description", "")).strip():
        raise ValidationError("valuables need a description the owner can claim against")
    if not creating(values):
        return
    live = store.list_lower(
        "cloakroom_tickets", "tag_code", str(values["tag_code"]), where={"status": "stored"}
    )
    if live:
        raise ConflictError(f"tag {values['tag_code']!r} is already on a stored item")
    stored = store.sum_field("cloakroom_tickets", "items", {"status": "stored"})
    if stored + int(values["items"]) > HOOK_CAPACITY:
        raise ConflictError(
            f"the cloakroom holds {stored} items; capacity is {HOOK_CAPACITY} hooks"
        )


def _check_claim(store: Store, values: Record) -> None:
    ticket = store.get("cloakroom_tickets", int(values["ticket_id"]))
    expected = collection_fee_cents(
        str(ticket["kind"]), int(ticket["items"]), bool(int(values["lost_ticket"]))
    )
    if int(values["paid_cents"]) != expected:
        raise ValidationError(f"paid_cents must be the computed {expected}")
    if creating(values) and ticket["status"] not in ("stored", "unclaimed"):
        raise ConflictError(f"ticket #{ticket['id']} is {ticket['status']}")
    if parse_ts(str(values["claimed_at"])) < parse_ts(str(ticket["stored_at"])):
        raise ValidationError("claimed_at cannot precede storage")


def _check_disposal(store: Store, values: Record) -> None:
    ticket = store.get("cloakroom_tickets", int(values["ticket_id"]))
    if not creating(values):
        return
    if ticket["status"] != "unclaimed":
        raise ConflictError(f"ticket #{ticket['id']} is {ticket['status']}, not unclaimed")
    if parse_ts(str(values["disposed_at"])) < parse_ts(unclaimed_at(str(ticket["stored_at"]))):
        raise ValidationError("property cannot be disposed before its unclaimed date")


TICKET_SPEC = spec(
    "cloakroom_tickets",
    tag_code=text(max_length=40),
    owner_name=text(),
    owner_email=email("owner_email"),
    kind=text(choices=ITEM_KINDS),
    items=count(minimum=1, maximum=20),
    weight_grams=count(maximum=100_000),
    description=text(max_length=300, required=False, default=""),
    fee_cents=money(),
    stored_at=stamp(),
    stored_by=text(),
    status=status("stored", TICKET_STATUSES),
    transitions={
        "stored": ("collected", "unclaimed"),
        "unclaimed": ("collected", "donated", "disposed"),
    },
    validate=_check_ticket,
)

CLAIM_SPEC = recorded_spec(
    "cloakroom_claims",
    ticket_id=ref(),
    claimed_at=stamp(),
    claimant_name=text(),
    lost_ticket=flag(),
    paid_cents=money(),
    validate=_check_claim,
)

DISPOSAL_SPEC = recorded_spec(
    "cloakroom_disposals",
    ticket_id=ref(),
    disposed_at=stamp(),
    method=text(choices=("donated", "disposed")),
    handled_by=text(),
    validate=_check_disposal,
)


def _check_audit(_store: Store, values: Record) -> None:
    expected = 1 if int(values["items_counted"]) == int(values["items_expected"]) else 0
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {expected}")


AUDIT_SPEC = recorded_spec(
    "cloakroom_audits",
    audited_at=stamp(),
    auditor_name=text(),
    items_counted=count(maximum=10_000),
    items_expected=count(maximum=10_000),
    passed=flag(),
    validate=_check_audit,
)

SPECS = specs_of(TICKET_SPEC, CLAIM_SPEC, DISPOSAL_SPEC, AUDIT_SPEC)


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


def quote_storage(kind: str, items: int, lost_ticket: bool) -> Record:
    """Storage and collection money for one kind (viewer-safe)."""
    return {
        "kind": kind,
        "items": items,
        "fee_cents": fee_for(kind, items),
        "collection_cents": collection_fee_cents(kind, items, lost_ticket),
        "unclaimed_days": UNCLAIMED_DAYS,
    }
