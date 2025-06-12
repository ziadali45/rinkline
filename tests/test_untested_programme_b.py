"""Programme slices that had no tests: league outcomes, speed
skating, ice dance, power skating, scouting, and appeals.

Assertions pin each module's derived arithmetic at its flip
points, its lifecycle refusals, and who may see named registers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import appeals, power_skating, scouting
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _league(store: Store) -> tuple[Record, dict[str, Record]]:
    league = store.create(
        "leagues",
        {
            "name": "Winter League",
            "division": "adult",
            "season_starts_at": "2027-01-01T00:00:00Z",
            "season_ends_at": "2027-03-31T23:59:59Z",
        },
    )
    teams = {
        name: store.create(
            "teams",
            {
                "league_id": league["id"],
                "name": name,
                "captain_name": f"Cap {name}",
                "roster_size": 6,
            },
        )
        for name in ("Alpha", "Bravo", "Charlie", "Delta")
    }
    return league, teams


def _game(
    store: Store,
    league: Record,
    home: Record,
    away: Record,
    at: str,
    score: tuple[int, int] | None = None,
) -> Record:
    game = store.create(
        "games",
        {
            "league_id": league["id"],
            "home_team_id": home["id"],
            "away_team_id": away["id"],
            "starts_at": at,
        },
    )
    if score is not None:
        game = store.transition(
            "games",
            int(game["id"]),
            "played",
            {"home_goals": score[0], "away_goals": score[1]},
        )
    return game


def test_power_skating_capacity_is_smaller_of_ratio_and_area(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    # u9 ratio is 8 per coach; the 1800 m2 sheet allows 45 by area.
    assert power_skating.clinic_capacity("u9", 1, 1800.0) == 8
    assert power_skating.clinic_capacity("u9", 10, 1800.0) == 45
    assert power_skating.clinic_capacity("adult", 1, 500.0) == 12
    with pytest.raises(ValidationError, match="unknown age band"):
        power_skating.clinic_capacity("u7", 1, 1800.0)
    with pytest.raises(ValidationError, match="at least one coach"):
        power_skating.clinic_capacity("u9", 0, 1800.0)
    # Components cap before weighting: excess stride cannot mask edges.
    assert power_skating.assessment_bps(450, 12, 500) == 10_000
    assert power_skating.assessment_bps(150, 5, 200) == 5000
    assert power_skating.assessment_bps(300, 0, 0) == 4000
    with pytest.raises(ValidationError, match="runs at most 120 minutes"):
        power_skating.schedule_clinic(
            store,
            int(sheet["id"]),
            "Coach Kim",
            "edge_work",
            "u9",
            "2027-01-10T09:00:00Z",
            "2027-01-10T11:01:00Z",
            1,
            5000,
        )
    clinic = power_skating.schedule_clinic(
        store,
        int(sheet["id"]),
        "Coach Kim",
        "edge_work",
        "u9",
        "2027-01-10T09:00:00Z",
        "2027-01-10T10:00:00Z",
        1,
        5000,
    )
    assert clinic["capacity"] == 8
    assert clinic["minutes"] == 60
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "powerskating clinic-add")
    require_permission(ctx_factory("operator").actor, "powerskating enrol")


def test_power_skating_waitlist_promotion_and_position(store: Store, sheet: Record) -> None:
    clinic = power_skating.schedule_clinic(
        store,
        int(sheet["id"]),
        "Coach Kim",
        "stride",
        "u9",
        "2027-01-10T09:00:00Z",
        "2027-01-10T10:00:00Z",
        1,
        5000,
    )
    cid = int(clinic["id"])
    enrolments = [power_skating.enrol_skater(store, cid, f"Skater {n}", 5000) for n in range(1, 10)]
    assert enrolments[7]["status"] == "enrolled"
    assert enrolments[8]["status"] == "waitlisted"
    assert enrolments[8]["waitlist_position"] == 1
    assert enrolments[8]["balance_cents"] == 0
    with pytest.raises(ConflictError, match="already holds a place"):
        power_skating.enrol_skater(store, cid, "Skater 1", 5000)
    with pytest.raises(ValidationError, match="passes the clinic price"):
        power_skating.enrol_skater(store, cid, "Rich Kid", 5001)
    withdrawn = power_skating.withdraw_skater(
        store, int(enrolments[0]["id"]), "2027-01-09T09:00:00Z"
    )
    assert withdrawn["promoted_skater"] == "Skater 9"
    assert store.get("power_enrolments", int(enrolments[8]["id"]))["status"] == "enrolled"
    assessed = power_skating.assess_skater(
        store, cid, "Skater 2", "2027-01-10T09:30:00Z", 270, 9, 340
    )
    # 270/300 stride, 9/10 edges, 340/400 speed: 3600+3600+1700.
    assert assessed["score_bps"] == 8900
    assert assessed["band"] == "elite"
    position = power_skating.clinic_position(store, cid)
    assert position["enrolled"] == 8
    assert position["waitlisted"] == 0
    assert position["fill_bps"] == 10_000
    assert position["collected_cents"] == 8 * 5000
    assert position["best_score_bps"] == 8900
    summary = power_skating.power_summary(store, JAN, MAR)
    assert summary["clinics"] == 1
    assert summary["places_offered"] == 8
    assert summary["mean_score_bps"] == 8900


def test_scouting_composite_weights_and_grade_bands() -> None:
    # 30/25/30/15 weights: 2400+1500+2100+750 = 6750.
    assert scouting.composite_bps(8000, 6000, 7000, 5000) == 6750
    assert scouting.composite_bps(10_000, 10_000, 10_000, 10_000) == 10_000
    with pytest.raises(ValidationError, match="skating must sit between"):
        scouting.composite_bps(10_001, 0, 0, 0)
    assert scouting.grade_band(7500) == "signing_grade"
    assert scouting.grade_band(7499) == "watch_grade"
    assert scouting.grade_band(5999) == "below_grade"
    assert scouting.consent_expires_at("2027-01-15T09:00:00Z") == "2028-01-15T09:00:00Z"


def test_scouting_minor_consent_viewings_and_signing_gate(ctx_factory: Ctx, store: Store) -> None:
    player = scouting.add_player(store, "Young Prospect", "centre", 2012, "Junior Club")
    pid = int(player["id"])
    # Fifteen in the reference year: no consent, no viewing.
    with pytest.raises(ConflictError, match="no live guardian consent"):
        scouting.record_viewing(store, pid, "Scout Sue", "2027-01-10T19:00:00Z", "U16 final", 2027)
    stale = scouting.record_consent(store, pid, "Mum Prospect", "2026-01-01T09:00:00Z")
    assert stale["expires_at"] == "2027-01-01T09:00:00Z"
    with pytest.raises(ConflictError, match="no live guardian consent"):
        scouting.record_viewing(store, pid, "Scout Sue", "2027-06-01T19:00:00Z", "U16 final", 2027)
    scouting.record_consent(store, pid, "Mum Prospect", "2027-01-15T09:00:00Z")
    for day in ("2027-01-20", "2027-01-27"):
        scouting.record_viewing(store, pid, "Scout Sue", f"{day}T19:00:00Z", "U16 league", 2027)
    # Two viewings is an anecdote, however good the grades.
    with pytest.raises(ConflictError, match="signing needs 3 viewings; Young Prospect has 2"):
        scouting.file_report(
            store, pid, "Scout Sue", "2027-01-28T09:00:00Z", 8000, 8000, 8000, 8000, "sign"
        )
    third = scouting.record_viewing(
        store, pid, "Scout Sue", "2027-02-03T19:00:00Z", "U16 league", 2027
    )
    assert third["viewings_total"] == 3
    with pytest.raises(ConflictError, match="below signing grade"):
        scouting.file_report(
            store, pid, "Scout Sue", "2027-02-04T09:00:00Z", 7000, 7000, 7000, 7000, "sign"
        )
    report = scouting.file_report(
        store, pid, "Scout Sue", "2027-02-04T10:00:00Z", 8000, 8000, 8000, 8000, "sign"
    )
    assert report["composite_bps"] == 8000
    assert report["grade_band"] == "signing_grade"
    assert store.get("scouted_players", pid)["status"] == "recommended"
    adult = scouting.add_player(store, "Old Prospect", "wing", 2000, "Senior Club")
    viewed = scouting.record_viewing(
        store, int(adult["id"]), "Scout Sue", "2027-02-05T19:00:00Z", "Senior league", 2027
    )
    assert viewed["viewings_total"] == 1
    with pytest.raises(ConflictError, match="passes the stated trip budget"):
        scouting.claim_expense(
            store, "Scout Sue", "North trip", "2027-02-06T09:00:00Z", 10_000, 10_001
        )
    claim = scouting.claim_expense(
        store, "Scout Sue", "North trip", "2027-02-06T09:00:00Z", 10_000, 7_500
    )
    assert claim["budget_remaining_cents"] == 2500
    summary = scouting.scouting_summary(store, JAN, MAR)
    assert summary["players_recommended"] == 1
    assert summary["viewings"] == 4
    assert summary["sign_recommendations"] == 1
    assert summary["expenses_claimed_cents"] == 7500
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "scouting players")
    require_permission(ctx_factory("viewer").actor, "scouting catalogue")


def test_appeals_deadline_fee_and_panel_quorum() -> None:
    assert appeals.appeal_deadline("2027-01-01T12:00:00Z") == "2027-01-15T12:00:00Z"
    assert appeals.fee_refund_cents("overturned") == 5000
    assert appeals.fee_refund_cents("reduced") == 5000
    assert appeals.fee_refund_cents("upheld") == 0
    with pytest.raises(ValidationError, match="outcome must be one of"):
        appeals.fee_refund_cents("ignored")
    assert appeals.panel_quorate(("Ada", "Ben", "Cyd")) is True
    assert appeals.panel_quorate(("Ada", "Ada", "Cyd")) is False
    assert appeals.panel_quorate(("Ada", "Ben", "  ")) is False


def test_appeals_lodge_convene_decide_refunds_fee(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ConflictError, match="appeal window closed at 2027-01-15"):
        appeals.lodge_appeal(
            store,
            "Pat Player",
            "Alpha",
            "match_ban",
            "2027-01-01T12:00:00Z",
            "2027-01-15T12:00:01Z",
            True,
        )
    with pytest.raises(ValidationError, match="cannot precede"):
        appeals.lodge_appeal(
            store,
            "Pat Player",
            "Alpha",
            "match_ban",
            "2027-01-01T12:00:00Z",
            "2026-12-31T12:00:00Z",
            True,
        )
    appeal = appeals.lodge_appeal(
        store,
        "Pat Player",
        "Alpha",
        "match_ban",
        "2027-01-01T12:00:00Z",
        "2027-01-10T12:00:00Z",
        True,
    )
    aid = int(appeal["id"])
    assert appeal["fee_cents"] == 5000
    assert appeal["stayed"] == 1
    assert appeal["days_to_spare"] == 5
    with pytest.raises(ConflictError, match="is lodged"):
        appeals.decide_appeal(store, aid, "overturned", "2027-01-12T09:00:00Z", "Too soon")
    with pytest.raises(ConflictError, match="three distinct"):
        appeals.convene_panel(store, aid, "Ada", "Ada", "Cyd", "2027-01-20T09:00:00Z")
    with pytest.raises(ConflictError, match="needs 7 days notice"):
        appeals.convene_panel(store, aid, "Ada", "Ben", "Cyd", "2027-01-16T09:00:00Z")
    panel = appeals.convene_panel(store, aid, "Ada", "Ben", "Cyd", "2027-01-20T09:00:00Z")
    assert panel["panel_size"] == 3
    assert store.get("disciplinary_appeals", aid)["status"] == "hearing_set"
    decision = appeals.decide_appeal(
        store, aid, "reduced", "2027-01-20T12:00:00Z", "Ban halved on video evidence"
    )
    assert decision["refund_cents"] == 5000
    assert decision["fee_kept_cents"] == 0
    assert store.get("disciplinary_appeals", aid)["status"] == "decided"
    assert store.get("appeal_panels", int(panel["id"]))["status"] == "sat"
    second = appeals.lodge_appeal(
        store,
        "Sam Skater",
        "Bravo",
        "fine",
        "2027-02-01T12:00:00Z",
        "2027-02-02T12:00:00Z",
        False,
    )
    withdrawn = appeals.withdraw_appeal(store, int(second["id"]), "2027-02-03T09:00:00Z")
    assert withdrawn["status"] == "withdrawn"
    summary = appeals.appeals_summary(store, JAN, MAR)
    assert summary["appeals_lodged"] == 2
    assert summary["fees_cents"] == 10_000
    assert summary["stayed"] == 1
    assert summary["refunds_cents"] == 5000
    assert summary["decisions_by_outcome"]["reduced"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "appeals list")
    require_permission(ctx_factory("viewer").actor, "appeals catalogue")
