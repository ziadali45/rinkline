"""Charity skateathons: sponsored laps with capped pledges.

Rules unique to this slice:
- An event is one explicit window on one sheet label with a lap
  length in whole metres and a fundraising target in exact cents.
  The window must hold at least one full hour of skating and at
  most twelve, because lap counters work shifts, not marathons
  without end.
- A skater pledges a lap count before the start. Verified laps
  are recorded when they finish and may pass the pledge by at
  most half again: sponsors budgeted around the pledge, and the
  cap below is the second lock on what they can owe.
- A sponsor pledges per lap with a hard cap in cents. What they
  owe is the smaller of per-lap times verified laps and the cap,
  computed here and nowhere else, so the collection desk and the
  summary cannot disagree by a cent. A skater may not sponsor
  themselves; charity begins at home, but not on this ledger.
- Gift aid is a basis-point uplift on the amount owed, claimed
  only on pledges where the sponsor declared it, floored to the
  cent so the claim never rounds in the rink's favour.
- Collections are recorded against a pledge and may not pass the
  amount owed: overpayment is refused rather than banked, and a
  pledge is settled exactly when collections reach what is owed.
  Waiving a pledge is a manager decision with the row kept.
- Completing an event needs its window over and every skater
  finished or withdrawn, so nobody is still circling the ice
  while the total is announced.
- Sponsor and skater emails are sensitive: pledge lists, skater
  positions, and the summary need a manager; the event list and
  catalogue stay viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.charity_skateathon_services import (
    COLLECTION_SPEC,
    DEFAULT_GIFT_AID_BASIS_POINTS,
    EVENT_SPEC,
    EVENT_STATUSES,
    MAX_EVENT_MINUTES,
    MAX_GIFT_AID_BASIS_POINTS,
    MAX_LAP_METRES,
    MAX_PLEDGED_LAPS,
    MIN_EVENT_MINUTES,
    MIN_LAP_METRES,
    OVER_PLEDGE_BASIS_POINTS,
    PLEDGE_SPEC,
    PLEDGE_STATUSES,
    SKATER_SPEC,
    SKATER_STATUSES,
    SPECS,
    add_pledge,
    collect_pledge,
    complete_event,
    create_event,
    distance_metres,
    finish_skater,
    gift_aid_cents,
    pledge_due_cents,
    pledge_position,
    register_skater,
    skateathon_summary,
    verified_ceiling,
)

__all__ = (
    "COLLECTION_SPEC",
    "COMMANDS",
    "DEFAULT_GIFT_AID_BASIS_POINTS",
    "EVENT_SPEC",
    "EVENT_STATUSES",
    "MAX_EVENT_MINUTES",
    "MAX_GIFT_AID_BASIS_POINTS",
    "MAX_LAP_METRES",
    "MAX_PLEDGED_LAPS",
    "MIN_EVENT_MINUTES",
    "MIN_LAP_METRES",
    "OVER_PLEDGE_BASIS_POINTS",
    "PLEDGE_SPEC",
    "PLEDGE_STATUSES",
    "SKATER_SPEC",
    "SKATER_STATUSES",
    "SPECS",
    "add_pledge",
    "cancel_event",
    "catalogue",
    "collect",
    "collect_pledge",
    "complete",
    "complete_event",
    "create",
    "create_event",
    "distance_metres",
    "finish",
    "finish_skater",
    "gift_aid_cents",
    "list_events",
    "list_pledges",
    "open_event",
    "pledge",
    "pledge_due_cents",
    "pledge_position",
    "position",
    "register",
    "register_skater",
    "skateathon_summary",
    "start_skater",
    "summary",
    "verified_ceiling",
    "waive",
    "withdraw_skater",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    min_event_minutes=MIN_EVENT_MINUTES,
    max_event_minutes=MAX_EVENT_MINUTES,
    lap_metres_range=(MIN_LAP_METRES, MAX_LAP_METRES),
    over_pledge_basis_points=OVER_PLEDGE_BASIS_POINTS,
    default_gift_aid_basis_points=DEFAULT_GIFT_AID_BASIS_POINTS,
)
list_events = commands.lister("skateathons", order="starts_at", filters=("status",))
create = commands.delegate(
    create_event,
    "name",
    "charity_name",
    "sheet_label",
    "starts_at",
    "ends_at",
    "lap_metres:int",
    "target_cents:int",
)
open_event = commands.transitioner("skateathons", "open")
cancel_event = commands.transitioner("skateathons", "cancelled")
complete = commands.delegate(complete_event, "id:int", "at")
register = commands.delegate(
    register_skater, "event_id:int", "skater_name", "skater_email", "pledged_laps:int"
)
start_skater = commands.transitioner("skateathon_skaters", "skating")
withdraw_skater = commands.transitioner("skateathon_skaters", "withdrawn")
finish = commands.delegate(finish_skater, "id:int", "verified_laps:int", "at")
pledge = commands.delegate(
    add_pledge,
    "skater_id:int",
    "sponsor_name",
    "sponsor_email",
    "per_lap_cents:int",
    "cap_cents:int",
    "gift_aid_declared:flag",
    "pledged_at",
)
list_pledges = commands.lister(
    "skateathon_pledges", order="pledged_at", filters=("status",), int_filters=("skater_id",)
)
position = commands.delegate(pledge_position, "id:int")
collect = commands.delegate(
    collect_pledge, "id:int", "amount_cents:int", "collected_at", "method", "@actor"
)
waive = commands.transitioner("skateathon_pledges", "waived")
summary = commands.delegate(skateathon_summary, "window")

COMMANDS = commands.registry(
    "skateathon",
    ("catalogue", "Skateathon window and pledge rules.", catalogue),
    ("events", "Charity skateathon events.", list_events),
    ("create", "Plan a charity skateathon (manager).", create),
    ("open", "Open a planned skateathon (manager).", open_event),
    ("cancel", "Cancel a skateathon (manager).", cancel_event),
    ("complete", "Complete a finished skateathon (manager).", complete),
    ("register", "Register a skater with a lap pledge.", register),
    ("start-skater", "Send a registered skater onto the ice.", start_skater),
    ("withdraw-skater", "Withdraw a skater.", withdraw_skater),
    ("finish-skater", "Verify a finisher's laps (manager).", finish),
    ("pledge", "Pledge per lap up to a cap.", pledge),
    ("pledges", "Sponsor pledges (manager).", list_pledges),
    ("position", "One pledge's position (manager).", position),
    ("collect", "Collect against a pledge (manager).", collect),
    ("waive", "Waive a pledge (manager).", waive),
    ("summary", "Skateathon summary (manager).", summary),
)
