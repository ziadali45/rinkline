"""Game pucks: freezer batches, issue counts, and thaw discipline.

Rules unique to this slice:
- A puck bounces less frozen, so game pucks live in the puck
  freezer between -18.0 C and -12.0 C, recorded in exact tenths.
  A batch checked warmer than -12.0 C is not cleared for a game;
  the check, not somebody's memory of the dial, is the evidence.
- Pucks are counted, not estimated: a batch holds a stated number
  bought at a stated unit price in exact cents, issues to a game
  name the count taken, and returns name the count brought back.
  The shortfall is computed and charged to the game at unit price,
  because pucks that leave in kit bags are a cost with a number.
- A puck may be refrozen at most three times. Each issue after a
  thaw is a cycle; a batch past three cycles is practice-only and
  a game issue from it is refused, since rubber that has thawed
  all season plays like a tennis ball by March.
- Cracked or logo-worn pucks are culled by count with a reason,
  and the cull reduces the batch in the same transaction so the
  freezer count never includes pucks already in the bin.
- Batch list and freezer clearance are viewer-safe. Issues,
  returns, and culls need an operator; buying batches, prices,
  and the summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.pucks_domain import BATCH_SPEC as BATCH_SPEC
from rinkline.pucks_domain import CHECK_SPEC as CHECK_SPEC
from rinkline.pucks_domain import CULL_REASONS as CULL_REASONS
from rinkline.pucks_domain import CULL_SPEC as CULL_SPEC
from rinkline.pucks_domain import FREEZER_MAX_TENTHS_C as FREEZER_MAX_TENTHS_C
from rinkline.pucks_domain import FREEZER_MIN_TENTHS_C as FREEZER_MIN_TENTHS_C
from rinkline.pucks_domain import ISSUE_SPEC as ISSUE_SPEC
from rinkline.pucks_domain import MAX_REFREEZE_CYCLES as MAX_REFREEZE_CYCLES
from rinkline.pucks_domain import MIN_FREEZE_HOURS as MIN_FREEZE_HOURS
from rinkline.pucks_domain import PUCK_KINDS as PUCK_KINDS
from rinkline.pucks_domain import SPECS as SPECS
from rinkline.pucks_domain import freeze_ready_at as freeze_ready_at
from rinkline.pucks_domain import freezer_ok as freezer_ok
from rinkline.pucks_domain import shortfall_cents as shortfall_cents
from rinkline.pucks_services import buy_batch as buy_batch
from rinkline.pucks_services import cull_pucks as cull_pucks
from rinkline.pucks_services import freezer_clearance as freezer_clearance
from rinkline.pucks_services import issue_pucks as issue_pucks
from rinkline.pucks_services import pucks_summary as pucks_summary
from rinkline.pucks_services import record_freezer_check as record_freezer_check
from rinkline.pucks_services import return_pucks as return_pucks

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    puck_kinds=PUCK_KINDS,
    cull_reasons=CULL_REASONS,
    freezer_band_tenths_c=[FREEZER_MIN_TENTHS_C, FREEZER_MAX_TENTHS_C],
    max_refreeze_cycles=MAX_REFREEZE_CYCLES,
    min_freeze_hours=MIN_FREEZE_HOURS,
)
list_batches = commands.lister("puck_batches", order="code", filters=("kind", "status"))
buy = commands.delegate(
    buy_batch, "code", "kind", "bought:int", "unit_price_cents:int", "frozen_at"
)
check = commands.delegate(record_freezer_check, "checked_at", "temp_tenths_c:int", "checker_name")
clearance = commands.delegate(freezer_clearance, "at:date")
issue = commands.delegate(issue_pucks, "batch_id:int", "game_label", "issued:int", "issued_at")
return_ = commands.delegate(return_pucks, "id:int", "returned:int", "returned_at")
cull = commands.delegate(cull_pucks, "batch_id:int", "culled:int", "reason", "culled_at")
summary = commands.delegate(pucks_summary, "window")

COMMANDS = commands.registry(
    "pucks",
    ("catalogue", "Kinds, freezer band, refreeze limit.", catalogue),
    ("batches", "Puck batches.", list_batches),
    ("buy", "Buy a batch into the freezer (manager).", buy),
    ("freezer-check", "Check freezer temperature.", check),
    ("clearance", "May game pucks be issued?", clearance),
    ("issue", "Issue counted pucks to a game.", issue),
    ("return", "Return counted pucks.", return_),
    ("cull", "Cull damaged pucks.", cull),
    ("summary", "Pucks summary (manager).", summary),
)
