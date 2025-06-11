"""People slices that had no tests: staff clocking, stewards,
lone working, antidoping, and the press box.

Pay arithmetic with overtime, licence and crowd-ratio refusals,
check-in lateness and escalation discipline, sample custody, and
accreditation capacity are pinned where they flip.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import antidoping, lone_working, press_box, staff_clocking, stewards
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _staff(store: Store, name: str, wage: int = 2000) -> Record:
    return store.create(
        "staff_members",
        {
            "name": name,
            "role_title": "ice_technician",
            "hourly_wage_cents": wage,
            "hired_at": "2026-09-01T09:00:00Z",
        },
    )


def _shift(store: Store, staff_id: int, starts: str, ends: str, area: str = "ice") -> Record:
    return store.create(
        "staff_shifts",
        {"staff_id": staff_id, "starts_at": starts, "ends_at": ends, "area": area},
    )


def test_clock_in_window_and_clock_out_overtime_pay(ctx_factory: Ctx, store: Store) -> None:
    member = _staff(store, "Ivy Ice")
    shift = _shift(store, int(member["id"]), "2027-01-10T06:00:00Z", "2027-01-10T15:00:00Z")
    sid = str(shift["id"])
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="opens 30 minutes before"):
        staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T05:29:00Z"})
    with pytest.raises(ValidationError, match="after the shift ends"):
        staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T15:00:00Z"})
    started = staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T05:30:00Z"})
    assert started["status"] == "in_progress"
    with pytest.raises(ValidationError, match="must follow clock-in"):
        staff_clocking.clock_out(ctx, {"id": sid, "at": "2027-01-10T05:30:00Z"})
    with pytest.raises(ValidationError, match="fit inside the clocked span"):
        staff_clocking.clock_out(
            ctx, {"id": sid, "at": "2027-01-10T06:30:00Z", "break_minutes": "60"}
        )
    done = staff_clocking.clock_out(
        ctx, {"id": sid, "at": "2027-01-10T15:00:00Z", "break_minutes": "30"}
    )
    # 570 clocked minutes less the break: 480 plain, 60 at time-and-half.
    assert done["paid_minutes"] == 540
    assert done["pay_cents"] == 480 * 2000 // 60 + 60 * 3000 // 60
    with pytest.raises(ConflictError, match="is completed"):
        staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T15:30:00Z"})


def test_shift_swap_hours_totals_and_coverage_gaps(ctx_factory: Ctx, store: Store) -> None:
    ivy = _staff(store, "Ivy Ice")
    ron = _staff(store, "Ron Rentals", wage=1500)
    first = _shift(store, int(ivy["id"]), "2027-01-10T06:00:00Z", "2027-01-10T10:00:00Z")
    second = _shift(
        store, int(ivy["id"]), "2027-01-10T12:00:00Z", "2027-01-10T16:00:00Z", "rentals"
    )
    manager = ctx_factory("manager")
    with pytest.raises(ValidationError, match="already holds this shift"):
        staff_clocking.swap_shift(manager, {"id": str(second["id"]), "to_staff_id": str(ivy["id"])})
    swapped = staff_clocking.swap_shift(
        manager, {"id": str(second["id"]), "to_staff_id": str(ron["id"])}
    )
    assert swapped["staff_id"] == ron["id"]
    ctx = ctx_factory("operator")
    for shift, out_at in ((first, "2027-01-10T10:00:00Z"), (second, "2027-01-10T16:00:00Z")):
        staff_clocking.clock_in(ctx, {"id": str(shift["id"]), "at": str(shift["starts_at"])})
        staff_clocking.clock_out(ctx, {"id": str(shift["id"]), "at": out_at})
    hours = staff_clocking.hours(
        manager, {"from": "2027-01-10T00:00:00Z", "to": "2027-01-11T00:00:00Z"}
    )
    assert [(row["name"], row["paid_minutes"], row["pay_cents"]) for row in hours] == [
        ("Ivy Ice", 240, 8000),
        ("Ron Rentals", 240, 6000),
    ]
    coverage = staff_clocking.coverage(ctx_factory("viewer"), {"at": "2027-01-10T12:00:00Z"})
    assert coverage["scheduled_by_area"]["ice"] == 1
    assert coverage["scheduled_by_area"]["rentals"] == 1
    assert coverage["understaffed_areas"] == ["concessions", "front_desk", "plant"]
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "staff hours")
    require_permission(ctx_factory("viewer").actor, "shifts coverage")


def test_steward_ratios_flip_at_crowd_boundaries() -> None:
    assert stewards.stewards_required(0) == 0
    assert stewards.stewards_required(250) == 1
    assert stewards.stewards_required(251) == 2
    assert stewards.stewards_required(1200) == 5
    assert stewards.door_supervisors_required(1000) == 0
    assert stewards.door_supervisors_required(1001) == 2
    with pytest.raises(ValidationError, match="cannot be negative"):
        stewards.stewards_required(-1)


def test_steward_licence_overlap_cover_and_no_show_pay(ctx_factory: Ctx, store: Store) -> None:
    fixture = stewards.plan_fixture(
        store, "Derby night", "2027-01-16T19:00:00Z", "2027-01-16T22:00:00Z", 1200
    )
    assert fixture["stewards_required"] == 5
    assert fixture["door_supervisors_required"] == 2
    fid = int(fixture["id"])
    expired = stewards.register_steward(
        store, "Expired Ed", "steward", "SIA-OLD", "2027-01-15T00:00:00Z", 1500
    )
    with pytest.raises(ConflictError, match="before the fixture"):
        stewards.deploy_steward(store, fid, int(expired["id"]), "gate", "2027-01-16T18:00:00Z", 45)
    grades = ["door_supervisor", "door_supervisor", "steward", "steward", "steward"]
    deployments = []
    for index, grade in enumerate(grades, start=1):
        steward = stewards.register_steward(
            store, f"Steward {index}", grade, f"SIA-{index}", "2028-01-01T00:00:00Z", 1500
        )
        deployments.append(
            stewards.deploy_steward(
                store,
                fid,
                int(steward["id"]),
                f"post {index}",
                "2027-01-16T18:00:00Z",
                45,
            )
        )
    # Four and a half hours at 1500 cents is 6750, exact.
    assert deployments[0]["pay_cents"] == 6750
    other = stewards.plan_fixture(
        store, "Cup night", "2027-01-16T20:00:00Z", "2027-01-16T23:00:00Z", 400
    )
    with pytest.raises(ConflictError, match="already deployed to fixture"):
        stewards.deploy_steward(
            store,
            int(other["id"]),
            int(deployments[0]["steward_id"]),
            "gate",
            "2027-01-16T19:30:00Z",
            30,
        )
    cover = stewards.cover_check(store, fid)
    assert cover["covered"] is True
    assert cover["steward_shortfall"] == 0
    assert cover["door_shortfall"] == 0
    no_show = stewards.mark_attendance(
        store, int(deployments[4]["id"]), "no_show", "2027-01-16T19:05:00Z"
    )
    assert no_show["pay_cents"] == 0
    short = stewards.cover_check(store, fid)
    assert short["deployed"] == 4
    assert short["steward_shortfall"] == 1
    assert short["covered"] is False
    stewards.record_briefing(
        store, fid, "2027-01-16T18:30:00Z", "Head Harriet", 4, "gates and exits"
    )
    summary = stewards.steward_summary(store, JAN, FEB)
    assert summary["deployments"] == 5
    assert summary["no_shows"] == 1
    assert summary["pay_cents"] == 4 * 6750
    assert summary["briefings"] == 1
    assert summary["stewards_by_grade"]["door_supervisor"] == 2
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "stewards register-list")
    require_permission(ctx_factory("viewer").actor, "stewards catalogue")


def test_lone_working_intervals_lateness_and_second_contact() -> None:
    assert lone_working.checkins_due("2027-01-10T22:00:00Z", "2027-01-11T06:00:00Z", 60) == 8
    assert lone_working.checkins_due("2027-01-10T22:00:00Z", "2027-01-11T06:00:00Z", 90) == 5
    with pytest.raises(ValidationError, match="interval_minutes must be 15-240"):
        lone_working.checkins_due("2027-01-10T22:00:00Z", "2027-01-11T06:00:00Z", 14)
    # Fifteen minutes of grace is not late; sixteen is.
    assert lone_working.is_late("2027-01-10T23:00:00Z", "2027-01-10T23:15:00Z") is False
    assert lone_working.is_late("2027-01-10T23:00:00Z", "2027-01-10T23:16:00Z") is True


def test_lone_shift_escalation_blocks_close_until_acknowledged(
    ctx_factory: Ctx, store: Store
) -> None:
    with pytest.raises(ValidationError, match="needs a named second_contact"):
        lone_working.plan_shift(
            store,
            "Night Ned",
            "ammonia_plant",
            "2027-01-10T22:00:00Z",
            "2027-01-11T06:00:00Z",
            60,
            "",
        )
    shift = lone_working.plan_shift(
        store,
        "Night Ned",
        "ammonia_plant",
        "2027-01-10T22:00:00Z",
        "2027-01-11T06:00:00Z",
        60,
        "Supervisor Sue",
    )
    assert shift["checkins_due"] == 8
    sid = int(shift["id"])
    lone_working.start_shift(store, sid, "2027-01-10T22:00:00Z")
    on_time = lone_working.check_in(
        store, sid, "2027-01-10T23:00:00Z", "2027-01-10T23:10:00Z", "plant normal"
    )
    assert on_time["late"] is False
    overdue = lone_working.overdue_shifts(store, datetime(2027, 1, 11, 0, 40, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["next_due_at"] == "2027-01-11T00:10:00Z"
    assert overdue[0]["minutes_overdue"] == 30
    late = lone_working.check_in(
        store, sid, "2027-01-11T00:10:00Z", "2027-01-11T00:41:00Z", "radio flat"
    )
    assert late["late"] is True
    escalation = lone_working.raise_escalation(
        store, sid, "2027-01-11T01:00:00Z", "missed check-in"
    )
    assert store.get("lone_shifts", sid)["status"] == "escalated"
    with pytest.raises(ConflictError, match="unacknowledged escalation"):
        lone_working.close_shift(store, sid, "2027-01-11T06:00:00Z")
    acked = lone_working.acknowledge_escalation(
        store, int(escalation["id"]), "Supervisor Sue", "2027-01-11T01:20:00Z"
    )
    assert acked["acknowledged_by"] == "Supervisor Sue"
    assert store.get("lone_shifts", sid)["status"] == "active"
    closed = lone_working.close_shift(store, sid, "2027-01-11T06:00:00Z")
    assert closed["status"] == "closed"
    summary = lone_working.lone_summary(store, JAN, FEB)
    assert summary["checkins"] == 2
    assert summary["checkins_late"] == 1
    assert summary["escalations"] == 1
    assert summary["escalations_open"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lonework shifts")
    require_permission(ctx_factory("operator").actor, "lonework checkin")


def test_antidoping_gap_arithmetic_and_station_discipline(ctx_factory: Ctx, store: Store) -> None:
    assert antidoping.observed_gap_minutes("2027-01-10T20:00:00Z", "2027-01-10T21:00:00Z") == 60
    with pytest.raises(ValidationError, match="before notification"):
        antidoping.observed_gap_minutes("2027-01-10T20:00:00Z", "2027-01-10T19:59:00Z")
    with pytest.raises(ConflictError, match="no station check"):
        antidoping.open_session(
            store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
        )
    failed = antidoping.record_station_check(
        store, "2027-01-10T18:00:00Z", True, False, True, "Checker Cyd"
    )
    assert failed["passed"] == 0
    assert failed["station_open"] is False
    with pytest.raises(ConflictError, match="failed its check today"):
        antidoping.open_session(
            store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
        )
    antidoping.record_station_check(store, "2027-01-10T19:00:00Z", True, True, True, "Checker Cyd")
    session = antidoping.open_session(
        store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
    )
    assert session["status"] == "open"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "antidoping samples")
    require_permission(ctx_factory("viewer").actor, "antidoping catalogue")


def test_antidoping_kit_custody_seal_match_and_handover(store: Store) -> None:
    antidoping.record_station_check(store, "2027-01-10T18:00:00Z", True, True, True, "Checker Cyd")
    session = antidoping.open_session(
        store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
    )
    kit = store.create(
        "sample_kits",
        {
            "kit_code": "KIT-1",
            "seal_number": "SEAL-99",
            "kind": "urine",
            "received_at": "2027-01-05T09:00:00Z",
        },
    )
    kid = int(kit["id"])
    with pytest.raises(ConflictError, match="not issued"):
        antidoping.seal_sample(
            store,
            int(session["id"]),
            kid,
            "SMP-1",
            "2027-01-10T20:05:00Z",
            "2027-01-10T20:40:00Z",
        )
    antidoping.issue_kit(store, kid, "2027-01-10T20:00:00Z")
    with pytest.raises(ConflictError, match="is issued"):
        antidoping.issue_kit(store, kid, "2027-01-10T20:01:00Z")
    sample = antidoping.seal_sample(
        store,
        int(session["id"]),
        kid,
        "SMP-1",
        "2027-01-10T20:05:00Z",
        "2027-01-10T21:20:00Z",
    )
    assert sample["gap_minutes"] == 75
    assert sample["gap_flagged"] is True  # past the observed hour
    assert store.get("sample_kits", kid)["status"] == "sealed"
    with pytest.raises(ConflictError, match="sample stands"):
        antidoping.void_kit(store, kid, "seal_broken", "2027-01-10T21:30:00Z")
    with pytest.raises(ConflictError, match="does not match kit seal SEAL-99"):
        antidoping.hand_over(
            store, int(sample["id"]), "Courier Cal", "SEAL-00", "2027-01-10T22:00:00Z"
        )
    with pytest.raises(ValidationError, match="before the sample was sealed"):
        antidoping.hand_over(
            store, int(sample["id"]), "Courier Cal", "SEAL-99", "2027-01-10T21:00:00Z"
        )
    handed = antidoping.hand_over(
        store, int(sample["id"]), "Courier Cal", "SEAL-99", "2027-01-10T22:00:00Z"
    )
    assert handed["courier_name"] == "Courier Cal"
    assert store.get("doping_samples", int(sample["id"]))["status"] == "handed_over"
    spare = store.create(
        "sample_kits",
        {
            "kit_code": "KIT-2",
            "seal_number": "SEAL-100",
            "kind": "blood",
            "received_at": "2027-01-05T09:00:00Z",
        },
    )
    voided = antidoping.void_kit(store, int(spare["id"]), "kit_damaged", "2027-01-10T22:30:00Z")
    assert voided["status"] == "void"
    assert voided["void_reason"] == "kit_damaged"
    summary = antidoping.antidoping_summary(store, JAN, FEB)
    assert summary["sessions"] == 1
    assert summary["samples_sealed"] == 1
    assert summary["gaps_flagged"] == 1
    assert summary["gap_minutes_total"] == 75
    assert summary["handovers"] == 1
    assert summary["kits_by_status"]["void"] == 1


def test_press_box_mixed_zone_window_bounds() -> None:
    assert press_box.mixed_zone_minutes("2027-01-10T22:00:00Z", "2027-01-10T23:30:00Z") == 90
    with pytest.raises(ValidationError, match="limit is 90"):
        press_box.mixed_zone_minutes("2027-01-10T22:00:00Z", "2027-01-10T23:31:00Z")
    with pytest.raises(ValidationError, match="must end after it starts"):
        press_box.mixed_zone_minutes("2027-01-10T22:00:00Z", "2027-01-10T22:00:00Z")


def test_press_accreditation_capacity_duplicate_and_window(ctx_factory: Ctx, store: Store) -> None:
    game = store.create(
        "press_games",
        {"game_label": "Derby night", "starts_at": "2027-01-16T19:00:00Z", "press_capacity": 2},
    )
    gid = int(game["id"])
    first = press_box.accredit(store, gid, "Rita Reporter", "Daily Ice", "press_box", None, None)
    assert first["press_seats_left"] == 1
    press_box.accredit(store, gid, "Paul Press", "Weekly Puck", "press_box", None, None)
    with pytest.raises(ConflictError, match="holds 2 and is full"):
        press_box.accredit(store, gid, "Late Larry", "Daily Ice", "press_box", None, None)
    with pytest.raises(ConflictError, match="already holds accreditation"):
        press_box.accredit(
            store,
            gid,
            "Rita Reporter",
            "Daily Ice",
            "mixed_zone",
            "2027-01-16T22:00:00Z",
            "2027-01-16T22:45:00Z",
        )
    with pytest.raises(ValidationError, match="must name its window"):
        press_box.accredit(store, gid, "Mia Mixed", "Daily Ice", "mixed_zone", None, None)
    mixed = press_box.accredit(
        store,
        gid,
        "Mia Mixed",
        "Daily Ice",
        "mixed_zone",
        "2027-01-16T22:00:00Z",
        "2027-01-16T22:45:00Z",
    )
    assert mixed["press_seats_left"] == 0  # mixed zone takes no press seat
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "pressbox accredit")
    require_permission(ctx_factory("operator").actor, "pressbox bib-issue")


def test_press_no_shows_bib_deposit_charge_and_outlet_flag(store: Store) -> None:
    game = store.create(
        "press_games",
        {"game_label": "Derby night", "starts_at": "2027-01-16T19:00:00Z", "press_capacity": 10},
    )
    gid = int(game["id"])
    photo = press_box.accredit(store, gid, "Pete Photo", "Daily Ice", "photo_position", None, None)
    press_box.collect(store, int(photo["id"]), "2027-01-16T18:00:00Z")
    bib = store.create("photo_bibs", {"bib_number": 7})
    issue = press_box.issue_bib(store, int(bib["id"]), int(photo["id"]), "2027-01-16T18:05:00Z")
    assert issue["deposit_cents"] == 2500
    assert issue["bib_number"] == 7
    returned = press_box.return_bib(store, int(issue["id"]), "2027-01-16T22:00:00Z")
    assert returned["charged_cents"] == 0
    assert store.get("photo_bibs", int(bib["id"]))["status"] == "in_stock"
    second = press_box.issue_bib(store, int(bib["id"]), int(photo["id"]), "2027-01-16T22:05:00Z")
    charged = press_box.charge_bib(store, int(second["id"]), "2027-01-17T09:00:00Z")
    assert charged["charged_cents"] == 2500
    assert store.get("photo_bibs", int(bib["id"]))["status"] == "lost"
    for name in ("Absent One", "Absent Two", "Absent Three"):
        press_box.accredit(store, gid, name, "Flaky Gazette", "press_box", None, None)
    with pytest.raises(ValidationError, match="at or after puck drop"):
        press_box.mark_no_shows(store, gid, datetime(2027, 1, 16, 18, 59, tzinfo=UTC))
    marked = press_box.mark_no_shows(store, gid, datetime(2027, 1, 16, 19, 0, tzinfo=UTC))
    assert len(marked) == 3
    summary = press_box.press_summary(store, JAN, FEB)
    assert summary["no_shows"] == 3
    assert summary["outlets_flagged"] == ["Flaky Gazette"]
    assert summary["bib_charges_cents"] == 2500
    assert summary["bibs_out"] == 0
    assert summary["collected"] == 1
