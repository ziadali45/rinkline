"""Stewards domain: constants, pure rules, validators, and specs.

Split from ``stewards`` so the declarative half reads separately
from the service and CLI layer; ``stewards`` re-exports these
names for existing callers.
"""

from __future__ import annotations

import math

from rinkline.errors import ValidationError
from rinkline.store import count, money, ref, spec, stamp, status, text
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
