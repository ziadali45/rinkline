"""Cloakroom: tagged property, claims, and unclaimed disposal.

Rules unique to this slice:
- Every stored item sits on a numbered tag with an exact fee by
  kind in cents; one live ticket per tag and a fixed hook
  capacity, both enforced in the storing transaction.
- Collection pays the computed fee, and a lost ticket adds a
  flat fee and is collected by the named owner only — the tag
  is the claim, so losing it changes who may claim.
- Property unclaimed after an exact number of days is swept to
  unclaimed at an explicit date and only then donated or
  disposed, with the disposal record and ticket moving together.
- Owner names and valuables descriptions are sensitive:
  registers, positions, and the summary need a manager. Storing
  and collecting are operator work; catalogue and quote name
  nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.cloakroom_services import (
    AUDIT_SPEC,
    CLAIM_SPEC,
    DISPOSAL_SPEC,
    FEE_CENTS,
    HOOK_CAPACITY,
    ITEM_KINDS,
    LOST_TICKET_FEE_CENTS,
    SPECS,
    TICKET_SPEC,
    TICKET_STATUSES,
    UNCLAIMED_DAYS,
    cloakroom_position,
    cloakroom_summary,
    collect_item,
    collection_fee_cents,
    dispose_item,
    fee_for,
    grams_from_kg,
    owner_history,
    quote_storage,
    record_audit,
    store_item,
    sweep_unclaimed,
    unclaimed_at,
)

__all__ = (
    "AUDIT_SPEC",
    "CLAIM_SPEC",
    "COMMANDS",
    "DISPOSAL_SPEC",
    "FEE_CENTS",
    "HOOK_CAPACITY",
    "ITEM_KINDS",
    "LOST_TICKET_FEE_CENTS",
    "SPECS",
    "TICKET_SPEC",
    "TICKET_STATUSES",
    "UNCLAIMED_DAYS",
    "audit",
    "catalogue",
    "cloakroom_position",
    "cloakroom_summary",
    "collect",
    "collect_item",
    "collection_fee_cents",
    "dispose",
    "dispose_item",
    "fee_for",
    "grams_from_kg",
    "history",
    "owner_history",
    "position",
    "quote",
    "quote_storage",
    "record_audit",
    "store",
    "store_item",
    "summary",
    "sweep",
    "sweep_unclaimed",
    "tickets",
    "unclaimed_at",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    item_kinds=ITEM_KINDS,
    hook_capacity=HOOK_CAPACITY,
    unclaimed_days=UNCLAIMED_DAYS,
    lost_ticket_fee_cents=LOST_TICKET_FEE_CENTS,
)
quote = commands.calculator(quote_storage, "kind", "items:int", "lost_ticket:flag")
store = commands.delegate(
    store_item,
    "tag_code",
    "owner_name",
    "owner_email",
    "kind",
    "items:int",
    "weight_grams:int",
    "description?",
    "stored_at:datestr",
    "@actor",
)
tickets = commands.lister("cloakroom_tickets", order="stored_at", filters=("kind", "status"))
collect = commands.delegate(
    collect_item, "id:int", "claimed_at:datestr", "claimant_name", "lost_ticket:flag"
)
sweep = commands.delegate(sweep_unclaimed, "at:date")
dispose = commands.delegate(dispose_item, "id:int", "disposed_at:datestr", "method", "@actor")
audit = commands.delegate(record_audit, "audited_at:datestr", "@actor", "items_counted:int")
history = commands.delegate(owner_history, "owner_email")
position = commands.delegate(cloakroom_position)
summary = commands.delegate(cloakroom_summary, "window")

COMMANDS = commands.registry(
    "cloakroom",
    ("catalogue", "Item kinds, hooks, unclaimed days.", catalogue),
    ("quote", "Storage and collection money.", quote),
    ("store", "Store property on a tag.", store),
    ("tickets", "Ticket register (manager).", tickets),
    ("collect", "Collect property, fee computed.", collect),
    ("sweep", "Mark property unclaimed (manager).", sweep),
    ("dispose", "Donate or dispose unclaimed property (manager).", dispose),
    ("audit", "Count hooks against the register.", audit),
    ("history", "One owner's tickets (manager).", history),
    ("position", "Hooks, tickets, and fees (manager).", position),
    ("summary", "Cloakroom summary over a window (manager).", summary),
)
