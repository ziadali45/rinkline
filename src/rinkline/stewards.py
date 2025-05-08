"""Matchday stewards: deployment, licences, and crowd ratios.

Rules unique to this slice:
- A steward carries an SIA licence number with an explicit
  expiry date. Deployment to a fixture after that expiry is
  refused inside the transaction — an expired licence is not a
  paperwork detail, it voids the deployment. Licence numbers
  are sensitive: the steward register is manager-only.
- Crowd cover is exact: one steward per 250 spectators, rounded
  up, and at least two of the deployed team must hold the
  door-supervisor grade once the crowd passes 1,000. The cover
  check names the shortfall instead of returning a bare false.
- A steward cannot be deployed twice to overlapping fixtures,
  and a no-show is recorded against the deployment so the
  ratio that actually stood on the night is the ratio reported.
- The catalogue is viewer-safe; everything naming a steward
  needs a manager, and pay money never leaves that role.
"""

from __future__ import annotations

import math
from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

STEWARD_GRADES = ("steward", "door_supervisor", "head_steward")
SPECTATORS_PER_STEWARD = 250
DOOR_SUPERVISOR_CROWD = 1_000
MIN_DOOR_SUPERVISORS = 2


def stewards_required(crowd: int) -> int:
    """Stewards needed for a crowd: one per 250, rounded up."""
    if crowd < 0:
        raise ValidationError("crowd cannot be negative")
    return math.ceil(crowd / SPECTATORS_PER_STEWARD)


def door_supervisors_required(crowd: int) -> int:
    """Door supervisors needed once the crowd passes 1,000."""
    if crowd < 0:
        raise ValidationError("crowd cannot be negative")
    return MIN_DOOR_SUPERVISORS if crowd > DOOR_SUPERVISOR_CROWD else 0


STEWARD_SPEC = spec(
    "matchday_stewards",
    name=text(max_length=80),
    grade=text(choices=STEWARD_GRADES),
    sia_licence=text(max_length=24),
    licence_expires_at=stamp(),
    hourly_cents=money(),
    status=status("active", ("active", "suspended", "left")),
    unique=("sia_licence",),
    transitions={
        "active": ("suspended", "left"),
        "suspended": ("active", "left"),
    },
)

FIXTURE_SPEC = spec(
    "steward_fixtures",
    label=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    expected_crowd=count(maximum=100_000),
    status=status("planned", ("planned", "completed", "cancelled")),
    transitions={"planned": ("completed", "cancelled")},
)

DEPLOYMENT_SPEC = spec(
    "steward_deployments",
    fixture_id=ref(),
    steward_id=ref(),
    post=text(max_length=60),
    deployed_at=stamp(),
    hours_tenths=count(minimum=1, maximum=240),
    pay_cents=money(default=0),
    status=status("deployed", ("deployed", "attended", "no_show", "stood_down")),
    transitions={"deployed": ("attended", "no_show", "stood_down")},
)

BRIEFING_SPEC = recorded_spec(
    "steward_briefings",
    fixture_id=ref(),
    briefed_at=stamp(),
    head_steward=text(max_length=80),
    stewards_present=count(maximum=1_000),
    topics=text(max_length=200),
)

SPECS = specs_of(STEWARD_SPEC, FIXTURE_SPEC, DEPLOYMENT_SPEC, BRIEFING_SPEC)


# -- service layer ---------------------------------------------------
def register_steward(
    store: Store,
    name: str,
    grade: str,
    sia_licence: str,
    licence_expires_at: str,
    hourly_cents: int,
) -> Record:
    """Register a steward with licence expiry and hourly rate."""
    parse_ts(licence_expires_at, "licence_expires_at")
    return store.add(
        "matchday_stewards",
        name=name,
        grade=grade,
        sia_licence=sia_licence,
        licence_expires_at=licence_expires_at,
        hourly_cents=hourly_cents,
    )


def plan_fixture(
    store: Store, label: str, starts_at: str, ends_at: str, expected_crowd: int
) -> Record:
    """Plan a fixture and state the cover it will need."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    if ends <= starts:
        raise ValidationError("ends_at must sit after starts_at")
    entry = store.add(
        "steward_fixtures",
        label=label,
        starts_at=starts_at,
        ends_at=ends_at,
        expected_crowd=expected_crowd,
    )
    entry["stewards_required"] = stewards_required(expected_crowd)
    entry["door_supervisors_required"] = door_supervisors_required(expected_crowd)
    return entry


def deploy_steward(
    store: Store,
    fixture_id: int,
    steward_id: int,
    post: str,
    deployed_at: str,
    hours_tenths: int,
) -> Record:
    """Deploy one steward, licence- and overlap-checked."""
    parse_ts(deployed_at, "deployed_at")
    with store.transaction():
        fixture = store.get_in("steward_fixtures", fixture_id, ("planned",), "fixture")
        steward = store.get_in("matchday_stewards", steward_id, ("active",), "steward")
        if parse_ts(str(fixture["starts_at"])) > parse_ts(str(steward["licence_expires_at"])):
            raise ConflictError(
                f"licence {steward['sia_licence']} expires "
                f"{steward['licence_expires_at']}, before the fixture"
            )
        for other in store.list(
            "steward_deployments", where={"steward_id": steward_id, "status": "deployed"}
        ):
            booked = store.get("steward_fixtures", int(other["fixture_id"]))
            if booked["status"] != "planned":
                continue
            if parse_ts(str(booked["starts_at"])) < parse_ts(str(fixture["ends_at"])) and parse_ts(
                str(fixture["starts_at"])
            ) < parse_ts(str(booked["ends_at"])):
                raise ConflictError(
                    f"steward already deployed to fixture #{booked['id']} "
                    f"{booked['label']!r} over that window"
                )
        pay = int(steward["hourly_cents"]) * hours_tenths // 10
        entry = store.add(
            "steward_deployments",
            fixture_id=fixture_id,
            steward_id=steward_id,
            post=post,
            deployed_at=deployed_at,
            hours_tenths=hours_tenths,
            pay_cents=pay,
        )
    entry["pay_cents"] = pay
    return entry


def mark_attendance(store: Store, deployment_id: int, outcome: str, at: str) -> Record:
    """Record attended, no-show, or stood-down for a deployment."""
    parse_ts(at, "at")
    if outcome not in ("attended", "no_show", "stood_down"):
        raise ValidationError(f"outcome must be attended, no_show, or stood_down: {outcome!r}")
    with store.transaction():
        store.get_in("steward_deployments", deployment_id, ("deployed",), "deployment")
        extra = {"pay_cents": 0} if outcome == "no_show" else {}
        return store.transition("steward_deployments", deployment_id, outcome, extra)


def record_briefing(
    store: Store,
    fixture_id: int,
    briefed_at: str,
    head_steward: str,
    stewards_present: int,
    topics: str,
) -> Record:
    """Record the pre-match briefing and who actually stood."""
    parse_ts(briefed_at, "briefed_at")
    with store.transaction():
        store.get_in("steward_fixtures", fixture_id, ("planned",), "fixture")
        return store.add(
            "steward_briefings",
            fixture_id=fixture_id,
            briefed_at=briefed_at,
            head_steward=head_steward,
            stewards_present=stewards_present,
            topics=topics,
        )


def cover_check(store: Store, fixture_id: int) -> Record:
    """Deployed cover against the exact crowd ratio."""
    fixture = store.get("steward_fixtures", fixture_id)
    crowd = int(fixture["expected_crowd"])
    deployed = store.list(
        "steward_deployments", where={"fixture_id": fixture_id, "status": "deployed"}
    )
    door = 0
    for row in deployed:
        steward = store.get("matchday_stewards", int(row["steward_id"]))
        if steward["grade"] in ("door_supervisor", "head_steward"):
            door += 1
    needed = stewards_required(crowd)
    door_needed = door_supervisors_required(crowd)
    return {
        "fixture_id": fixture_id,
        "expected_crowd": crowd,
        "deployed": len(deployed),
        "stewards_required": needed,
        "steward_shortfall": max(0, needed - len(deployed)),
        "door_supervisors": door,
        "door_supervisors_required": door_needed,
        "door_shortfall": max(0, door_needed - door),
        "covered": len(deployed) >= needed and door >= door_needed,
    }


def steward_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Deployments, no-shows, briefing count, and pay money."""
    w = store.window(start, end)
    return {
        "fixtures": w.count("steward_fixtures", "starts_at"),
        "deployments": w.count("steward_deployments", "deployed_at"),
        "attended": w.count("steward_deployments", "deployed_at", status="attended"),
        "no_shows": w.count("steward_deployments", "deployed_at", status="no_show"),
        "pay_cents": w.total("steward_deployments", "pay_cents", "deployed_at"),
        "briefings": w.count("steward_briefings", "briefed_at"),
        "stewards_by_grade": w.groups("matchday_stewards", "grade", STEWARD_GRADES),
        "stewards_by_status": w.groups(
            "matchday_stewards", "status", ("active", "suspended", "left")
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    steward_grades=STEWARD_GRADES,
    spectators_per_steward=SPECTATORS_PER_STEWARD,
    door_supervisor_crowd=DOOR_SUPERVISOR_CROWD,
    min_door_supervisors=MIN_DOOR_SUPERVISORS,
)
list_stewards = commands.lister("matchday_stewards", order="name", filters=("grade", "status"))
list_fixtures = commands.lister("steward_fixtures", order="starts_at", filters=("status",))
register = commands.delegate(
    register_steward, "name", "grade", "sia_licence", "licence_expires_at", "hourly_cents:int"
)
plan = commands.delegate(plan_fixture, "label", "starts_at", "ends_at", "expected_crowd:int")
deploy = commands.delegate(
    deploy_steward, "fixture_id:int", "steward_id:int", "post", "deployed_at", "hours_tenths:int"
)
attendance = commands.delegate(mark_attendance, "id:int", "outcome", "at")
briefing = commands.delegate(
    record_briefing,
    "fixture_id:int",
    "briefed_at",
    "head_steward",
    "stewards_present:int",
    "topics",
)
cover = commands.delegate(cover_check, "fixture_id:int")
suspend = commands.dated_transitioner("matchday_stewards", "suspended")
summary = commands.delegate(steward_summary, "window")

COMMANDS = commands.registry(
    "stewards",
    ("catalogue", "Steward grades and crowd ratios.", catalogue),
    ("register-list", "Steward register (licences, manager).", list_stewards),
    ("register", "Register a steward (manager).", register),
    ("fixtures", "Planned fixtures and crowd cover.", list_fixtures),
    ("plan", "Plan a fixture (manager).", plan),
    ("deploy", "Deploy a steward (manager).", deploy),
    ("attendance", "Mark deployment attendance (manager).", attendance),
    ("briefing", "Record a steward briefing (manager).", briefing),
    ("cover", "Cover check for one fixture (manager).", cover),
    ("suspend", "Suspend a steward (manager).", suspend),
    ("summary", "Steward summary (manager).", summary),
)
