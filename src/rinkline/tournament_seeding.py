"""Tournament seeding: ranking entrants into a fair bracket.

Rules unique to this slice:
- A seeding pool belongs to one tournament name and one division,
  with a bracket size that must be a power of two between four
  and sixty-four, because a bracket that is not is a spreadsheet
  argument waiting for the first round.
- Entrants carry ranking points from the season in whole points.
  Seeds are computed from points, then head-to-head wins between
  tied entrants, then the earlier entry stamp, so the order is
  deterministic and reproducible from the rows alone; nobody
  seeds by reputation in the bar afterwards.
- The bracket pairs highest against lowest in the standard fold:
  seed one meets the last seed, seed two the second last, and
  when entrants fall short of the bracket size the top seeds
  take the byes, counted exactly, never handed out by favour.
- A pool locks once the draw is published. Late entrants after
  the lock join a reserve list in entry order and may replace a
  withdrawal before the first match, inheriting the withdrawn
  seed so the published bracket does not reshuffle.
- Withdrawal after the first match is a walkover, not a reseeding:
  the opponent advances and the seed stays empty in the record,
  because rewriting history mid-tournament helps nobody.
- Points disputes are lodged against an entrant with a reason
  and resolved by correcting the points before the lock; after
  the lock a dispute can only be recorded, not acted on, and the
  summary says how many arrived too late.
- Entrant names are programme information: the pool, seeds, and
  bracket stay viewer-safe; disputes and the summary, which name
  who argued about points, need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.tournament_seeding_services import (
    BRACKET_SIZES,
    DISPUTE_SPEC,
    DISPUTE_STATUSES,
    DIVISIONS,
    ENTRANT_SPEC,
    ENTRANT_STATUSES,
    MAX_POINTS,
    MEETING_SPEC,
    POOL_SPEC,
    POOL_STATUSES,
    SPECS,
    bracket_pairs,
    bye_count,
    draw_bracket,
    enter_pool,
    lock_pool,
    lodge_dispute,
    record_meeting,
    replace_withdrawal,
    resolve_dispute,
    seed_order,
    seeding_summary,
)

__all__ = (
    "BRACKET_SIZES",
    "COMMANDS",
    "DISPUTE_SPEC",
    "DISPUTE_STATUSES",
    "DIVISIONS",
    "ENTRANT_SPEC",
    "ENTRANT_STATUSES",
    "MAX_POINTS",
    "MEETING_SPEC",
    "POOL_SPEC",
    "POOL_STATUSES",
    "SPECS",
    "bracket_pairs",
    "bye_count",
    "catalogue",
    "complete",
    "create",
    "dispute",
    "draw",
    "draw_bracket",
    "enter",
    "enter_pool",
    "list_disputes",
    "list_entrants",
    "list_pools",
    "lock",
    "lock_pool",
    "lodge_dispute",
    "meeting",
    "record_meeting",
    "replace_withdrawal",
    "resolve",
    "resolve_dispute",
    "seed_order",
    "seeding_summary",
    "summary",
    "withdraw",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    bracket_sizes=BRACKET_SIZES, divisions=DIVISIONS, max_points=MAX_POINTS
)
list_pools = commands.lister("seeding_pools", order="entries_close_at", filters=("status",))
create = commands.creator(
    "seeding_pools", ("tournament_name", "division", "bracket_size", "entries_close_at")
)
enter = commands.delegate(enter_pool, "pool_id:int", "entrant_name", "points:int", "entered_at")
list_entrants = commands.lister(
    "seeding_entrants", order="seed", filters=("status",), int_filters=("pool_id",)
)
meeting = commands.delegate(
    record_meeting, "pool_id:int", "winner_id:int", "loser_id:int", "met_at"
)
lock = commands.delegate(lock_pool, "id:int", "at")
draw = commands.delegate(draw_bracket, "id:int")
withdraw = commands.delegate(replace_withdrawal, "id:int", "at")
dispute = commands.delegate(
    lodge_dispute, "entrant_id:int", "lodged_at", "reason", "corrected_points:int"
)
list_disputes = commands.lister("seeding_disputes", order="lodged_at", filters=("status",))
resolve = commands.delegate(resolve_dispute, "id:int", "upheld:flag")
complete = commands.transitioner("seeding_pools", "complete")
summary = commands.delegate(seeding_summary, "window")

COMMANDS = commands.registry(
    "seeding",
    ("catalogue", "Bracket sizes and divisions.", catalogue),
    ("pools", "Seeding pools.", list_pools),
    ("create", "Open a seeding pool (manager).", create),
    ("enter", "Enter an entrant with season points.", enter),
    ("entrants", "Entrants and seeds.", list_entrants),
    ("meeting", "Record a head-to-head meeting.", meeting),
    ("lock", "Lock entries and assign seeds (manager).", lock),
    ("draw", "Publish the bracket draw (manager).", draw),
    ("withdraw", "Withdraw; a reserve inherits the seed.", withdraw),
    ("dispute", "Dispute an entrant's points.", dispute),
    ("disputes", "Points disputes (manager).", list_disputes),
    ("resolve-dispute", "Resolve a points dispute (manager).", resolve),
    ("complete", "Complete a drawn pool (manager).", complete),
    ("summary", "Seeding summary (manager).", summary),
)
