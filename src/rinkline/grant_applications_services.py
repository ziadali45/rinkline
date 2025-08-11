"""Service layer for grant_applications: specs, pure rules, and domain logic.

Split from ``grant_applications`` (grant applications: match
funding, milestones, and clawback) so the declarative half reads
separately from the CLI
wiring; ``grant_applications`` re-exports these names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

FUNDERS = ("council", "national_lottery", "sport_federation", "energy_trust", "community_fund")
SPEND_CATEGORIES = ("plant", "ice_surface", "accessibility", "energy", "coaching", "safeguarding")
INELIGIBLE_CATEGORIES = ("hospitality", "prize_money", "debt_repayment")
APPLICATION_STATUSES = ("draft", "lodged", "awarded", "rejected", "closed")
MILESTONE_STATUSES = ("pending", "evidenced", "claimed", "waived")
MIN_SHARE_BASIS_POINTS = 500
MAX_SHARE_BASIS_POINTS = 9_500


def award_cents(eligible_cents: int, share_basis_points: int) -> int:
    """Award from eligible cost at the funder share, floored."""
    if eligible_cents < 1:
        raise ValidationError("eligible_cents must be positive")
    if not MIN_SHARE_BASIS_POINTS <= share_basis_points <= MAX_SHARE_BASIS_POINTS:
        raise ValidationError(
            f"share_basis_points must be {MIN_SHARE_BASIS_POINTS}-{MAX_SHARE_BASIS_POINTS}"
        )
    return eligible_cents * share_basis_points // 10_000


def match_cents(eligible_cents: int, share_basis_points: int) -> int:
    """The rink's own money: eligible cost the share leaves."""
    return eligible_cents - award_cents(eligible_cents, share_basis_points)


def milestone_cap_cents(award: int, cap_basis_points: int) -> int:
    """One milestone's drawdown cap from its share of the award."""
    if award < 1:
        raise ValidationError("award must be positive")
    if not 1 <= cap_basis_points <= 10_000:
        raise ValidationError("cap_basis_points must be 1-10000")
    return award * cap_basis_points // 10_000


def clawback_cents(
    eligible_cents: int, spent_cents: int, share_basis_points: int, drawn_cents: int
) -> int:
    """Grant repayable when eligible spend falls short of plan."""
    if spent_cents < 0 or drawn_cents < 0:
        raise ValidationError("spent and drawn must not be negative")
    earned = award_cents(min(spent_cents, eligible_cents), share_basis_points) if spent_cents else 0
    return max(0, drawn_cents - earned)


def _check_application(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "grant window")
    deadline = parse_ts(str(values["funder_deadline_at"]), "funder_deadline_at")
    if deadline >= ends:
        raise ValidationError("funder_deadline_at must sit before the grant ends")
    expected = award_cents(int(values["eligible_cents"]), int(values["share_basis_points"]))
    if int(values["award_cents"]) != expected:
        raise ValidationError(f"award_cents must be the computed {expected}")


def _check_milestone(store: Store, values: Record) -> None:
    if not creating(values):
        return
    application = store.get("grant_applications", int(values["application_id"]))
    evidence = parse_ts(str(values["evidence_due_at"]), "evidence_due_at")
    if (
        not parse_ts(str(application["starts_at"]))
        <= evidence
        <= parse_ts(str(application["ends_at"]))
    ):
        raise ConflictError("milestone evidence date sits outside the grant window")
    others = store.list("grant_milestones", where={"application_id": values["application_id"]})
    total_bp = sum(int(row["cap_basis_points"]) for row in others if row["status"] != "waived")
    if total_bp + int(values["cap_basis_points"]) > 10_000:
        raise ConflictError(
            f"milestone caps would reach {total_bp + int(values['cap_basis_points'])} "
            "basis points, over the whole award"
        )


def _claimed_for_milestone(store: Store, milestone_id: int) -> int:
    return store.sum_field(
        "grant_claims", "amount_cents", {"milestone_id": milestone_id, "status": "recorded"}
    )


def _check_claim(store: Store, values: Record) -> None:
    if not creating(values):
        return
    milestone = store.get_in(
        "grant_milestones", int(values["milestone_id"]), ("evidenced", "claimed"), "milestone"
    )
    application = store.get_in(
        "grant_applications", int(milestone["application_id"]), ("awarded",), "application"
    )
    claimed_at = parse_ts(str(values["claimed_at"]), "claimed_at")
    if claimed_at < parse_ts(str(milestone["evidence_due_at"])):
        raise ConflictError("milestone cannot be claimed before its evidence date")
    if claimed_at > parse_ts(str(application["ends_at"])):
        raise ConflictError("claim sits after the grant end; it cannot be backdated")
    cap = milestone_cap_cents(int(application["award_cents"]), int(milestone["cap_basis_points"]))
    already = _claimed_for_milestone(store, int(values["milestone_id"]))
    if already + int(values["amount_cents"]) > cap:
        raise ConflictError(
            f"claims would reach {already + int(values['amount_cents'])} cents, "
            f"over the milestone cap {cap}"
        )


def _check_spend(store: Store, values: Record) -> None:
    if not creating(values):
        return
    if str(values["category"]) in INELIGIBLE_CATEGORIES:
        raise ValidationError(f"{values['category']} spend is ineligible for grant funding")
    application = store.get_in(
        "grant_applications",
        int(values["application_id"]),
        ("awarded", "lodged"),
        "application",
    )
    spent_at = parse_ts(str(values["spent_at"]), "spent_at")
    if (
        not parse_ts(str(application["starts_at"]))
        <= spent_at
        <= parse_ts(str(application["ends_at"]))
    ):
        raise ConflictError("spend sits outside the grant window")


APPLICATION_SPEC = spec(
    "grant_applications",
    project_name=text(max_length=100),
    funder=text(choices=FUNDERS),
    contact_email=email(),
    eligible_cents=money(maximum=100_000_000),
    share_basis_points=count(minimum=MIN_SHARE_BASIS_POINTS, maximum=MAX_SHARE_BASIS_POINTS),
    award_cents=money(maximum=100_000_000),
    funder_deadline_at=stamp(),
    starts_at=stamp(),
    ends_at=stamp(),
    lodged_at=stamp(required=False),
    status=status("draft", APPLICATION_STATUSES),
    transitions={
        "draft": ("lodged", "rejected"),
        "lodged": ("awarded", "rejected"),
        "awarded": ("closed",),
    },
    unique=("project_name",),
    validate=_check_application,
)

MILESTONE_SPEC = spec(
    "grant_milestones",
    application_id=ref(),
    label=text(max_length=100),
    cap_basis_points=count(minimum=1, maximum=10_000),
    evidence_due_at=stamp(),
    status=status("pending", MILESTONE_STATUSES),
    transitions={"pending": ("evidenced", "waived"), "evidenced": ("claimed", "waived")},
    validate=_check_milestone,
)

CLAIM_SPEC = recorded_spec(
    "grant_claims",
    milestone_id=ref(),
    claimed_at=stamp(),
    amount_cents=money(),
    operator_name=text(max_length=80),
    validate=_check_claim,
)

SPEND_SPEC = recorded_spec(
    "grant_spend",
    application_id=ref(),
    spent_at=stamp(),
    category=text(choices=SPEND_CATEGORIES + INELIGIBLE_CATEGORIES),
    supplier_name=text(max_length=80),
    amount_cents=money(),
    validate=_check_spend,
)

SPECS = specs_of(APPLICATION_SPEC, MILESTONE_SPEC, CLAIM_SPEC, SPEND_SPEC)
