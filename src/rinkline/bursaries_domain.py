"""Bursaries domain: constants, pure rules, validators, and specs.

Split from ``bursaries`` so the declarative half reads separately
from the service and CLI layer; ``bursaries`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

BANDS = (
    (2_500_000, 10_000),
    (3_200_000, 7_500),
    (3_900_000, 5_000),
    (4_500_000, 2_500),
)
PURPOSES = ("fees", "kit", "travel", "lessons", "competition")
MAX_INSTALMENTS = 12


def covered_bps(household_income_cents: int) -> int:
    if household_income_cents < 0:
        raise ValidationError("household_income_cents must not be negative")
    for ceiling, bps in BANDS:
        if household_income_cents <= ceiling:
            return bps
    return 0


def award_cents(cost_cents: int, household_income_cents: int) -> int:
    """Covered share of a cost, exact cents, floored."""
    if cost_cents < 1:
        raise ValidationError("cost_cents must be at least 1")
    return cost_cents * covered_bps(household_income_cents) // 10_000


def instalment_plan(total_cents: int, instalments: int) -> list[int]:
    """Exact split; remainder cents ride on the first instalment."""
    if total_cents < 1:
        raise ValidationError("total_cents must be at least 1")
    if not 1 <= instalments <= MAX_INSTALMENTS:
        raise ValidationError(f"instalments must be 1-{MAX_INSTALMENTS}")
    base, remainder = divmod(total_cents, instalments)
    return [base + remainder] + [base] * (instalments - 1)


def _application(store: Store, application_id: int) -> Record:
    return store.get("bursary_applications", application_id)


def _validate_application(store: Store, values: Record) -> None:
    if covered_bps(int(values["household_income_cents"])) == 0:
        raise ValidationError("household income is above the bursary ceiling")
    if creating(values):
        for row in store.list("bursary_applications", where={"season": values["season"]}):
            same = str(row["skater_name"]).lower() == str(values["skater_name"]).lower()
            if same and row["status"] in ("pending", "awarded"):
                raise ConflictError(
                    f"{values['skater_name']!r} already has a live {values['season']} application"
                )


def _validate_award(store: Store, values: Record) -> None:
    if not creating(values):
        return
    application = _application(store, int(values["application_id"]))
    if application["status"] != "pending":
        raise ConflictError(f"application #{application['id']} is {application['status']}")
    if str(values["decided_by"]).lower() == str(application["coach_name"]).lower():
        raise ConflictError("the applicant's coach cannot decide their bursary")
    expected = award_cents(
        int(application["cost_cents"]), int(application["household_income_cents"])
    )
    if int(values["amount_cents"]) != expected:
        raise ValidationError(f"amount_cents must be the band-computed {expected}")
    instalment_plan(expected, int(values["instalments"]))


def _validate_payment(store: Store, values: Record) -> None:
    if not creating(values):
        return
    award = store.get("bursary_awards", int(values["award_id"]))
    plan = instalment_plan(int(award["amount_cents"]), int(award["instalments"]))
    paid = [
        row
        for row in store.list("bursary_payments", where={"award_id": award["id"]})
        if row["status"] == "paid"
    ]
    index = int(values["instalment_number"]) - 1
    if index >= len(plan):
        raise ValidationError(f"award #{award['id']} has {len(plan)} instalments")
    if any(int(row["instalment_number"]) == index + 1 for row in paid):
        raise ConflictError(f"instalment {index + 1} is already paid")
    if int(values["amount_cents"]) != plan[index]:
        raise ValidationError(
            f"instalment {index + 1} is {plan[index]} cents, not {values['amount_cents']}"
        )


APPLICATION_SPEC = spec(
    "bursary_applications",
    skater_name=text(),
    season=text(max_length=20),
    purpose=text(choices=PURPOSES),
    cost_cents=money(),
    household_income_cents=money(maximum=100_000_000),
    coach_name=text(),
    applied_at=stamp(),
    status=status("pending", ("pending", "awarded", "refused", "withdrawn")),
    transitions={"pending": ("awarded", "refused", "withdrawn")},
    validate=_validate_application,
)

AWARD_SPEC = spec(
    "bursary_awards",
    application_id=ref(),
    decided_at=stamp(),
    decided_by=text(),
    amount_cents=money(),
    instalments=count(minimum=1, maximum=MAX_INSTALMENTS),
    status=status("active", ("active", "completed", "revoked")),
    transitions={"active": ("completed", "revoked")},
    validate=_validate_award,
)

PAYMENT_SPEC = spec(
    "bursary_payments",
    award_id=ref(),
    instalment_number=count(minimum=1, maximum=MAX_INSTALMENTS),
    paid_at=stamp(),
    amount_cents=money(),
    status=status("paid", ("paid", "void")),
    transitions={"paid": ("void",)},
    validate=_validate_payment,
)

SPECS = {s.table: s for s in (APPLICATION_SPEC, AWARD_SPEC, PAYMENT_SPEC)}
