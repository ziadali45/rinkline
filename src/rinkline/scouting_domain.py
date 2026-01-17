"""Scouting domain: composite grades, consent, and specs.

Position weights, sign threshold, consent expiry, grade bands,
and the player/consent/viewing/report/expense specs, split from
logging viewings under guardian-consent discipline.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

POSITIONS = ("goaltender", "defence", "centre", "wing")
RECOMMENDATIONS = ("sign", "watch", "pass")
# Composite weights in basis points, summing to 10000.
WEIGHTS_BPS = {"skating": 3000, "puck_skill": 2500, "hockey_sense": 3000, "compete": 1500}
MIN_VIEWINGS_TO_SIGN = 3
CONSENT_DAYS = 365
SIGN_THRESHOLD_BPS = 7500


def composite_bps(skating: int, puck_skill: int, hockey_sense: int, compete: int) -> int:
    """Weighted composite grade in basis points of a hundred."""
    grades = {
        "skating": skating,
        "puck_skill": puck_skill,
        "hockey_sense": hockey_sense,
        "compete": compete,
    }
    for name, grade in grades.items():
        if grade < 0 or grade > 10_000:
            raise ValidationError(f"{name} must sit between 0 and 10000 basis points")
    return sum(grades[name] * WEIGHTS_BPS[name] for name in grades) // 10_000


def consent_expires_at(granted_at: str) -> str:
    """Guardian consent expiry, one season after it was granted."""
    return format_ts(parse_ts(granted_at, "granted_at") + timedelta(days=CONSENT_DAYS))


def grade_band(composite: int) -> str:
    """Signing band for a composite grade."""
    if composite >= SIGN_THRESHOLD_BPS:
        return "signing_grade"
    if composite >= 6000:
        return "watch_grade"
    return "below_grade"


PLAYER_SPEC = spec(
    "scouted_players",
    player_name=text(max_length=80),
    position=text(choices=POSITIONS),
    birth_year=count(minimum=1990, maximum=2030),
    club=text(max_length=80),
    status=status("watching", ("watching", "recommended", "signed", "passed")),
    transitions={
        "watching": ("recommended", "passed"),
        "recommended": ("signed", "watching", "passed"),
    },
)
CONSENT_SPEC = spec(
    "scouting_consents",
    player_id=ref(),
    guardian_name=text(max_length=80),
    granted_at=stamp(),
    status=status("recorded", ("recorded", "withdrawn")),
    transitions={"recorded": ("withdrawn",)},
)
VIEWING_SPEC = recorded_spec(
    "scout_viewings",
    player_id=ref(),
    scout_name=text(max_length=80),
    viewed_at=stamp(),
    game_label=text(max_length=80),
)
REPORT_SPEC = recorded_spec(
    "scout_reports",
    player_id=ref(),
    scout_name=text(max_length=80),
    reported_at=stamp(),
    skating_bps=count(maximum=10_000),
    puck_skill_bps=count(maximum=10_000),
    hockey_sense_bps=count(maximum=10_000),
    compete_bps=count(maximum=10_000),
    composite_bps=count(maximum=10_000),
    recommendation=text(choices=RECOMMENDATIONS),
)
EXPENSE_SPEC = spec(
    "scout_expenses",
    scout_name=text(max_length=80),
    trip_label=text(max_length=80),
    claimed_at=stamp(),
    budget_cents=money(),
    claimed_cents=money(),
    status=status("claimed", ("claimed", "paid", "refused")),
    transitions={"claimed": ("paid", "refused")},
)
SPECS = specs_of(PLAYER_SPEC, CONSENT_SPEC, VIEWING_SPEC, REPORT_SPEC, EXPENSE_SPEC)
