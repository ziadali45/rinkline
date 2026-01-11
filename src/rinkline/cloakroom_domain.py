"""Cloakroom domain: item fees, unclaimed days, and specs.

Hook capacity, ticket/claim/disposal/audit validators, storage
quote arithmetic, and specs, split from handing items over.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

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


def quote_storage(kind: str, items: int, lost_ticket: bool) -> Record:
    """Storage and collection money for one kind (viewer-safe)."""
    return {
        "kind": kind,
        "items": items,
        "fee_cents": fee_for(kind, items),
        "collection_cents": collection_fee_cents(kind, items, lost_ticket),
        "unclaimed_days": UNCLAIMED_DAYS,
    }
