"""Coach contracts: notice, buyout, and session guarantees.

Rules unique to this slice:
- A contract states its notice period in whole days and its
  guaranteed sessions a week; ending it inside the notice
  period triggers a buyout of the unworked notice at the
  weekly rate, computed in exact cents, never negotiated
  from memory in the corridor.
- The weekly rate is sessions times the session fee, and a
  contract whose stored rate disagrees is refused, so payroll
  and the contract cannot quietly tell two stories.
- A coach cannot hold two live contracts over overlapping
  windows, and a contract cannot start before the coach's
  safeguarding certificate was issued — the dates are checked
  against explicit operator dates in the transaction.
- Delivered sessions are recorded against the contract; a
  week under the guarantee still pays the guarantee, and the
  shortfall is stated in sessions, because a guarantee that
  evaporates in a quiet week is not a guarantee.
- Performance reviews score in basis points against stated
  criteria and a review under the floor puts the contract on
  a recorded improvement plan with a review date, rather
  than a vague warning nobody can audit later.
- Coach pay and contract terms are sensitive: contracts,
  sessions, reviews, positions, and the summary need a
  manager. The catalogue and the buyout quote are
  viewer-safe and name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.coach_contracts_ops import (
    contract_position,
    contract_summary,
    create_contract,
    end_contract,
    expiring_contracts,
    give_notice,
    kind_position,
    quote_buyout,
    record_review,
    record_session_week,
)
from rinkline.coach_contracts_services import (
    CONTRACT_KINDS,
    CONTRACT_SPEC,
    CONTRACT_STATUSES,
    IMPROVEMENT_FLOOR_BASIS_POINTS,
    MAX_NOTICE_DAYS,
    MIN_NOTICE_DAYS,
    NOTICE_SPEC,
    REVIEW_CRITERIA,
    REVIEW_SPEC,
    SESSION_WEEK_SPEC,
    SPECS,
    buyout_cents,
    guaranteed_pay_cents,
    weekly_rate_cents,
)

__all__ = (
    "COMMANDS",
    "CONTRACT_KINDS",
    "CONTRACT_SPEC",
    "CONTRACT_STATUSES",
    "IMPROVEMENT_FLOOR_BASIS_POINTS",
    "MAX_NOTICE_DAYS",
    "MIN_NOTICE_DAYS",
    "NOTICE_SPEC",
    "REVIEW_CRITERIA",
    "REVIEW_SPEC",
    "SESSION_WEEK_SPEC",
    "SPECS",
    "add_contract",
    "buyout_cents",
    "catalogue",
    "contract_position",
    "contract_summary",
    "create_contract",
    "end",
    "end_contract",
    "expiring",
    "expiring_contracts",
    "give_notice",
    "guaranteed_pay_cents",
    "kind_position",
    "kind_position_cmd",
    "list_contracts",
    "list_reviews",
    "notice",
    "position",
    "quote",
    "quote_buyout",
    "record_review",
    "record_session_week",
    "review",
    "session_week",
    "summary",
    "weekly_rate_cents",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    contract_kinds=CONTRACT_KINDS,
    review_criteria=REVIEW_CRITERIA,
    improvement_floor_basis_points=IMPROVEMENT_FLOOR_BASIS_POINTS,
)
quote = commands.calculator(
    quote_buyout,
    "sessions_per_week:int",
    "session_fee_cents:int",
    "notice_days:int",
    "notice_given_at:datestr",
    "ends_at:datestr",
)
list_contracts = commands.lister(
    "coach_contracts", order="starts_at", filters=("kind", "status"), int_filters=("coach_id",)
)
add_contract = commands.delegate(
    create_contract,
    "coach_id:int",
    "kind",
    "sessions_per_week:int",
    "session_fee_cents:int",
    "notice_days:int",
    "starts_at:datestr",
    "ends_at:datestr",
)
notice = commands.delegate(give_notice, "id:int", "given_at:datestr", "given_by", "reason")
end = commands.delegate(end_contract, "id:int", "ends_at:datestr")
session_week = commands.delegate(
    record_session_week, "contract_id:int", "week_starts_at:datestr", "sessions_delivered:int"
)
review = commands.delegate(
    record_review,
    "contract_id:int",
    "reviewed_at:datestr",
    "criterion",
    "score_basis_points:int",
    "@actor",
)
list_reviews = commands.lister(
    "contract_reviews",
    order="reviewed_at",
    filters=("criterion", "status"),
    int_filters=("contract_id",),
)
expiring = commands.delegate(expiring_contracts, "at:date", "within_days:int")
position = commands.delegate(contract_position, "contract_id:int")
kind_position_cmd = commands.delegate(kind_position, "kind")
summary = commands.delegate(contract_summary, "window")

COMMANDS = commands.registry(
    "coachcontracts",
    ("catalogue", "Contract kinds and review criteria.", catalogue),
    ("quote", "Weekly rate and buyout by notice dates.", quote),
    ("contracts", "Coach contract register (manager).", list_contracts),
    ("contract-add", "Open a coach contract (manager).", add_contract),
    ("notice", "Give contractual notice (manager).", notice),
    ("end", "End a contract; buyout computed (manager).", end),
    ("session-week", "Record a guaranteed session week (manager).", session_week),
    ("review", "Record a performance review (manager).", review),
    ("reviews", "Review register (manager).", list_reviews),
    ("expiring", "Contracts ending in a horizon (manager).", expiring),
    ("position", "One contract's pay and reviews (manager).", position),
    ("kind-position", "Contracts of one kind (manager).", kind_position_cmd),
    ("summary", "Contract summary over a window (manager).", summary),
)
