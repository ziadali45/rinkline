"""Coach contracts: notice buyout and the session guarantee.

Ending inside the notice period buys out the unworked days
at the weekly rate, a quiet week still pays the guaranteed
sessions, and a review under the floor starts a recorded
improvement plan.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import coach_contracts as contracts
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
JUN = datetime(2027, 6, 1, tzinfo=UTC)


def _coach(store: Store, name: str = "Coach Ada") -> Record:
    return store.create(
        "coaches",
        {
            "name": name,
            "certified_level": 6,
            "hourly_rate_cents": 7_000,
            "max_students": 16,
        },
    )


def _contract(store: Store, coach_id: int) -> Record:
    return contracts.create_contract(
        store,
        coach_id,
        "head_coach",
        6,
        9_000,
        28,
        "2027-01-01T00:00:00Z",
        "2027-12-01T00:00:00Z",
    )


def test_weekly_rate_and_guarantee_arithmetic() -> None:
    assert contracts.weekly_rate_cents(6, 9_000) == 54_000
    assert contracts.guaranteed_pay_cents(4, 6, 9_000) == 54_000
    assert contracts.guaranteed_pay_cents(8, 6, 9_000) == 72_000
    with pytest.raises(ValidationError, match="must be positive"):
        contracts.weekly_rate_cents(0, 9_000)


def test_buyout_for_unworked_notice() -> None:
    given = "2027-03-01T09:00:00Z"
    assert contracts.buyout_cents(54_000, 28, given, "2027-03-29T09:00:00Z") == 0
    assert contracts.buyout_cents(54_000, 28, given, "2027-03-22T09:00:00Z") == 54_000
    assert contracts.buyout_cents(54_000, 28, given, "2027-03-01T09:00:00Z") == 216_000
    quote = contracts.quote_buyout(6, 9_000, 28, given, "2027-03-15T09:00:00Z")
    assert quote["weekly_rate_cents"] == 54_000
    assert quote["buyout_cents"] == 108_000
    with pytest.raises(ValidationError, match="notice_days must be"):
        contracts.buyout_cents(54_000, 7, given, "2027-03-15T09:00:00Z")


def test_contract_rate_derived_and_overlap_refused(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    assert contract["weekly_rate_cents"] == 54_000
    assert contract["coach_name"] == "Coach Ada"
    with pytest.raises(ConflictError, match="already holds live contract"):
        _contract(store, int(coach["id"]))


def test_contract_cannot_predate_safeguarding(store: Store) -> None:
    coach = _coach(store)
    store.create(
        "coach_certifications",
        {
            "coach_id": int(coach["id"]),
            "kind": "safeguarding",
            "level": 0,
            "certificate_number": "SAFE-1",
            "issued_at": "2027-02-01T09:00:00Z",
        },
    )
    with pytest.raises(ConflictError, match="safeguarding certificate"):
        _contract(store, int(coach["id"]))


def test_notice_then_early_end_buys_out_remainder(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    cid = int(contract["id"])
    notice = contracts.give_notice(
        store, cid, "2027-03-01T09:00:00Z", "rink", "programme restructure"
    )
    assert notice["notice_expires_at"] == "2027-03-29T09:00:00Z"
    assert store.get("coach_contracts", cid)["status"] == "notice"
    ended = contracts.end_contract(store, cid, "2027-03-15T09:00:00Z")
    assert ended["status"] == "ended"
    assert ended["buyout_cents"] == 108_000


def test_clean_notice_end_owes_no_buyout(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    cid = int(contract["id"])
    contracts.give_notice(store, cid, "2027-03-01T09:00:00Z", "coach", "moving abroad")
    ended = contracts.end_contract(store, cid, "2027-03-29T09:00:00Z")
    assert ended["buyout_cents"] == 0


def test_session_week_guarantee_and_duplicate_refused(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    cid = int(contract["id"])
    quiet = contracts.record_session_week(store, cid, "2027-02-01T00:00:00Z", 4)
    assert quiet["pay_cents"] == 54_000
    assert quiet["guarantee_shortfall_sessions"] == 2
    busy = contracts.record_session_week(store, cid, "2027-02-08T00:00:00Z", 8)
    assert busy["pay_cents"] == 72_000
    assert busy["guarantee_shortfall_sessions"] == 0
    with pytest.raises(ConflictError, match="already recorded"):
        contracts.record_session_week(store, cid, "2027-02-01T00:00:00Z", 6)
    with pytest.raises(ConflictError, match="outside the contract window"):
        contracts.record_session_week(store, cid, "2028-01-03T00:00:00Z", 6)


def test_review_under_floor_starts_improvement_plan(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    cid = int(contract["id"])
    strong = contracts.record_review(
        store, cid, "2027-03-01T09:00:00Z", "session_quality", 8_500, "manager-one"
    )
    assert strong["improvement_plan"] == 0
    weak = contracts.record_review(
        store, cid, "2027-03-02T09:00:00Z", "availability", 5_500, "manager-one"
    )
    assert weak["improvement_plan"] == 1
    assert weak["plan_review_at"] == "2027-04-13T09:00:00Z"


def test_position_and_summary(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    cid = int(contract["id"])
    contracts.record_session_week(store, cid, "2027-02-01T00:00:00Z", 4)
    contracts.record_session_week(store, cid, "2027-02-08T00:00:00Z", 8)
    contracts.record_review(
        store, cid, "2027-03-01T09:00:00Z", "athlete_progress", 5_000, "manager-one"
    )
    position = contracts.contract_position(store, cid)
    assert position["weeks_recorded"] == 2
    assert position["sessions_delivered"] == 12
    assert position["sessions_guaranteed"] == 12
    assert position["pay_cents"] == 126_000
    assert position["improvement_plans"] == 1
    summary = contracts.contract_summary(store, JAN, JUN)
    assert summary["contracts"] == 1
    assert summary["pay_cents"] == 126_000
    assert summary["improvement_plans"] == 1


def test_contract_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "coachcontracts quote")
    for command in (
        "coachcontracts contracts",
        "coachcontracts notice",
        "coachcontracts session-week",
    ):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_expiring_contracts_flag_clean_notice_window(store: Store) -> None:
    coach = _coach(store)
    _contract(store, int(coach["id"]))
    early = contracts.expiring_contracts(store, datetime(2027, 10, 1, tzinfo=UTC), 90)
    assert len(early) == 1
    assert early[0]["coach_name"] == "Coach Ada"
    assert early[0]["days_left"] == 61
    assert early[0]["notice_given"] is False
    assert early[0]["clean_notice_still_possible"] is True
    late = contracts.expiring_contracts(store, datetime(2027, 11, 20, tzinfo=UTC), 30)
    assert late[0]["days_left"] == 11
    assert late[0]["clean_notice_still_possible"] is False
    with pytest.raises(ValidationError, match="must be positive"):
        contracts.expiring_contracts(store, JAN, 0)


def test_kind_position_rates_and_pay(store: Store) -> None:
    coach = _coach(store)
    contract = _contract(store, int(coach["id"]))
    contracts.record_session_week(store, int(contract["id"]), "2027-02-01T00:00:00Z", 6)
    position = contracts.kind_position(store, "head_coach")
    assert position["contracts"] == 1
    assert position["weekly_rates_cents"] == 54_000
    assert position["sessions_delivered"] == 6
    assert position["pay_cents"] == 54_000
    with pytest.raises(ValidationError, match="unknown contract kind"):
        contracts.kind_position(store, "mascot")
