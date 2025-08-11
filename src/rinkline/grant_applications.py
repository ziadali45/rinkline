"""Grant applications: match funding, milestones, and clawback.

Rules unique to this slice:
- A grant funds a stated share of eligible cost in basis points,
  never a round number typed at the desk: the award is the
  eligible cost times the share, floored to the cent, and the
  rink's match is whatever the share leaves. A stored award
  that disagrees with the arithmetic is refused.
- Money is drawn against milestones, each with its own cap in
  basis points of the award, so the whole grant cannot be
  claimed for the first coat of paint. A milestone claim above
  its remaining cap is refused inside the transaction, and a
  milestone cannot be claimed before its evidence date.
- Spend is recorded against the project in exact cents with a
  supplier and a date inside the grant window; ineligible
  categories are named in the catalogue and refused, because
  grant audits fail on category, not on arithmetic.
- If the project underspends, the clawback is the same share
  of the unspent eligible cost, computed at close-out; an
  overspend earns no extra grant, however worthy the invoices.
- Deadlines are explicit operator dates: an application lodged
  after the funder deadline, or a claim after the grant end,
  is refused rather than backdated.
- Funder contacts and claim money are sensitive: applications,
  claims, positions, and the summary need a manager. Recording
  spend is operator work; the catalogue and the share quote
  are viewer-safe and name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.grant_applications_ops import (
    claim_milestone,
    close_out,
    create_application,
    funder_position,
    grant_position,
    grant_summary,
    lodge_application,
    quote_share,
    record_spend,
    stale_milestones,
)
from rinkline.grant_applications_services import (
    APPLICATION_SPEC,
    APPLICATION_STATUSES,
    CLAIM_SPEC,
    FUNDERS,
    INELIGIBLE_CATEGORIES,
    MAX_SHARE_BASIS_POINTS,
    MILESTONE_SPEC,
    MILESTONE_STATUSES,
    MIN_SHARE_BASIS_POINTS,
    SPECS,
    SPEND_CATEGORIES,
    SPEND_SPEC,
    award_cents,
    clawback_cents,
    match_cents,
    milestone_cap_cents,
)

__all__ = (
    "APPLICATION_SPEC",
    "APPLICATION_STATUSES",
    "CLAIM_SPEC",
    "COMMANDS",
    "FUNDERS",
    "INELIGIBLE_CATEGORIES",
    "MAX_SHARE_BASIS_POINTS",
    "MILESTONE_SPEC",
    "MILESTONE_STATUSES",
    "MIN_SHARE_BASIS_POINTS",
    "SPECS",
    "SPEND_CATEGORIES",
    "SPEND_SPEC",
    "add_application",
    "add_milestone",
    "award",
    "award_cents",
    "catalogue",
    "claim",
    "claim_milestone",
    "clawback_cents",
    "close",
    "close_out",
    "create_application",
    "evidence",
    "funder",
    "funder_position",
    "grant_position",
    "grant_summary",
    "list_applications",
    "list_milestones",
    "lodge",
    "lodge_application",
    "match_cents",
    "milestone_cap_cents",
    "position",
    "quote",
    "quote_share",
    "record_spend",
    "spend",
    "stale",
    "stale_milestones",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    funders=FUNDERS,
    spend_categories=SPEND_CATEGORIES,
    ineligible_categories=INELIGIBLE_CATEGORIES,
)
quote = commands.calculator(quote_share, "eligible_cents:int", "share_basis_points:int")
list_applications = commands.lister(
    "grant_applications", order="funder_deadline_at", filters=("funder", "status")
)
add_application = commands.delegate(
    create_application,
    "project_name",
    "funder",
    "contact_email",
    "eligible_cents:int",
    "share_basis_points:int",
    "funder_deadline_at:datestr",
    "starts_at:datestr",
    "ends_at:datestr",
)
lodge = commands.delegate(lodge_application, "id:int", "lodged_at:datestr")
award = commands.transitioner("grant_applications", "awarded")
add_milestone = commands.creator(
    "grant_milestones", ("application_id", "label", "cap_basis_points", "evidence_due_at")
)
list_milestones = commands.lister(
    "grant_milestones",
    order="evidence_due_at",
    filters=("status",),
    int_filters=("application_id",),
)
evidence = commands.transitioner("grant_milestones", "evidenced")
claim = commands.delegate(
    claim_milestone, "milestone_id:int", "claimed_at:datestr", "amount_cents:int", "@actor"
)
spend = commands.delegate(
    record_spend,
    "application_id:int",
    "spent_at:datestr",
    "category",
    "supplier_name",
    "amount_cents:int",
)
close = commands.delegate(close_out, "id:int", "closed_at:datestr")
stale = commands.delegate(stale_milestones, "at:date")
position = commands.delegate(grant_position, "application_id:int")
funder = commands.delegate(funder_position, "funder")
summary = commands.delegate(grant_summary, "window")

COMMANDS = commands.registry(
    "grants",
    ("catalogue", "Funders and spend categories.", catalogue),
    ("quote", "Award and match by eligible cost and share.", quote),
    ("applications", "Grant applications (manager).", list_applications),
    ("application-add", "Open a grant application (manager).", add_application),
    ("lodge", "Lodge before the funder deadline (manager).", lodge),
    ("award", "Mark an application awarded (manager).", award),
    ("milestone-add", "Add a drawdown milestone (manager).", add_milestone),
    ("milestones", "Milestone register (manager).", list_milestones),
    ("evidence", "Mark milestone evidence received (manager).", evidence),
    ("claim", "Draw against a milestone cap (manager).", claim),
    ("spend", "Record eligible project spend.", spend),
    ("close", "Close out and state clawback (manager).", close),
    ("stale", "Milestones past evidence, undrawn (manager).", stale),
    ("position", "Grant drawn, spent, clawback (manager).", position),
    ("funder", "One funder's applications and clawback (manager).", funder),
    ("summary", "Grant summary over a window (manager).", summary),
)
