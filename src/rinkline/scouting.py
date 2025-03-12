"""Scouting: player reports, viewings, and consent discipline.

Rules unique to this slice:
- A scout report grades skating, puck skill, hockey sense, and
  compete level in exact basis points of a hundred-point scale,
  and the composite is weighted arithmetic, not a vibe. Weights
  are catalogue constants so two scouts' numbers reconcile.
- One viewing is an anecdote. A player needs three recorded
  viewings before a report can recommend signing, and the
  recommendation check counts viewings in the same transaction.
- Reports on minors need recorded guardian consent before a
  viewing is logged. Consent is a dated record with the
  guardian's name, and it expires after one season.
- Reports name players, so the whole register is manager-only
  past the catalogue. A viewer sees the grading scale and
  nothing about any child the club is watching.
- Scout expenses are exact cents against a stated trip budget;
  a claim past budget is refused rather than trimmed silently.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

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

VIEWING_SPEC = spec(
    "scout_viewings",
    player_id=ref(),
    scout_name=text(max_length=80),
    viewed_at=stamp(),
    game_label=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

REPORT_SPEC = spec(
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
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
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

SPECS = {s.table: s for s in (PLAYER_SPEC, CONSENT_SPEC, VIEWING_SPEC, REPORT_SPEC, EXPENSE_SPEC)}


# -- service layer ---------------------------------------------------
def add_player(store: Store, player_name: str, position: str, birth_year: int, club: str) -> Record:
    """Add a scouted player to the watching register."""
    return store.create(
        "scouted_players",
        {
            "player_name": player_name,
            "position": position,
            "birth_year": birth_year,
            "club": club,
        },
    )


def record_consent(store: Store, player_id: int, guardian_name: str, granted_at: str) -> Record:
    """Record guardian consent with its season expiry attached."""
    parse_ts(granted_at, "granted_at")
    store.get("scouted_players", player_id)
    entry = store.create(
        "scouting_consents",
        {"player_id": player_id, "guardian_name": guardian_name, "granted_at": granted_at},
    )
    entry["expires_at"] = consent_expires_at(granted_at)
    return entry


def _consent_live(store: Store, player_id: int, at: datetime) -> bool:
    rows = store.list("scouting_consents", where={"player_id": player_id, "status": "recorded"})
    return any(
        parse_ts(str(row["granted_at"]))
        <= at
        < parse_ts(consent_expires_at(str(row["granted_at"])))
        for row in rows
    )


def record_viewing(
    store: Store,
    player_id: int,
    scout_name: str,
    viewed_at: str,
    game_label: str,
    reference_year: int,
) -> Record:
    """Log a viewing; a minor needs live guardian consent first."""
    viewed = parse_ts(viewed_at, "viewed_at")
    with store.transaction():
        player = store.get("scouted_players", player_id)
        if reference_year - int(player["birth_year"]) < 18 and not _consent_live(
            store, player_id, viewed
        ):
            raise ConflictError(f"no live guardian consent for {player['player_name']}")
        entry = store.create(
            "scout_viewings",
            {
                "player_id": player_id,
                "scout_name": scout_name,
                "viewed_at": viewed_at,
                "game_label": game_label,
            },
        )
    entry["viewings_total"] = store.count("scout_viewings", {"player_id": player_id})
    return entry


def file_report(
    store: Store,
    player_id: int,
    scout_name: str,
    reported_at: str,
    skating_bps: int,
    puck_skill_bps: int,
    hockey_sense_bps: int,
    compete_bps: int,
    recommendation: str,
) -> Record:
    """File a graded report; signing needs viewings and grade."""
    parse_ts(reported_at, "reported_at")
    composite = composite_bps(skating_bps, puck_skill_bps, hockey_sense_bps, compete_bps)
    with store.transaction():
        player = store.get("scouted_players", player_id)
        viewings = store.count("scout_viewings", {"player_id": player_id})
        if recommendation == "sign" and viewings < MIN_VIEWINGS_TO_SIGN:
            raise ConflictError(
                f"signing needs {MIN_VIEWINGS_TO_SIGN} viewings; "
                f"{player['player_name']} has {viewings}"
            )
        if recommendation == "sign" and composite < SIGN_THRESHOLD_BPS:
            raise ConflictError(f"composite {composite} bps is below signing grade")
        entry = store.create(
            "scout_reports",
            {
                "player_id": player_id,
                "scout_name": scout_name,
                "reported_at": reported_at,
                "skating_bps": skating_bps,
                "puck_skill_bps": puck_skill_bps,
                "hockey_sense_bps": hockey_sense_bps,
                "compete_bps": compete_bps,
                "composite_bps": composite,
                "recommendation": recommendation,
            },
        )
        if recommendation == "sign" and player["status"] == "watching":
            store.update("scouted_players", player_id, {"status": "recommended"})
    entry["grade_band"] = grade_band(composite)
    entry["viewings"] = viewings
    return entry


def claim_expense(
    store: Store,
    scout_name: str,
    trip_label: str,
    claimed_at: str,
    budget_cents: int,
    claimed_cents: int,
) -> Record:
    """Claim trip expenses inside the stated budget."""
    parse_ts(claimed_at, "claimed_at")
    if claimed_cents > budget_cents:
        raise ConflictError("claim passes the stated trip budget")
    entry = store.create(
        "scout_expenses",
        {
            "scout_name": scout_name,
            "trip_label": trip_label,
            "claimed_at": claimed_at,
            "budget_cents": budget_cents,
            "claimed_cents": claimed_cents,
        },
    )
    entry["budget_remaining_cents"] = budget_cents - claimed_cents
    return entry


def scouting_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Viewings, reports, and expenses over a window."""
    return {
        "players_watching": store.count("scouted_players", {"status": "watching"}),
        "players_recommended": store.count("scouted_players", {"status": "recommended"}),
        "viewings": store.count_between("scout_viewings", "viewed_at", start, end),
        "reports": store.count_between("scout_reports", "reported_at", start, end),
        "sign_recommendations": store.count_between(
            "scout_reports", "reported_at", start, end, {"recommendation": "sign"}
        ),
        "expenses_claimed_cents": store.sum_between(
            "scout_expenses", "claimed_cents", "claimed_at", start, end
        ),
        "players_by_position": store.group_counts("scouted_players", "position", choices=POSITIONS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    positions=POSITIONS,
    recommendations=RECOMMENDATIONS,
    weights_bps=WEIGHTS_BPS,
    min_viewings_to_sign=MIN_VIEWINGS_TO_SIGN,
    consent_days=CONSENT_DAYS,
    sign_threshold_bps=SIGN_THRESHOLD_BPS,
)
list_players = commands.lister(
    "scouted_players", order="player_name", filters=("position", "status")
)
add = commands.delegate(add_player, "player_name", "position", "birth_year:int", "club")
consent = commands.delegate(record_consent, "player_id:int", "guardian_name", "granted_at")
viewing = commands.delegate(
    record_viewing, "player_id:int", "scout_name", "viewed_at", "game_label", "reference_year:int"
)
report = commands.delegate(
    file_report,
    "player_id:int",
    "scout_name",
    "reported_at",
    "skating_bps:int",
    "puck_skill_bps:int",
    "hockey_sense_bps:int",
    "compete_bps:int",
    "recommendation",
)
expense = commands.delegate(
    claim_expense, "scout_name", "trip_label", "claimed_at", "budget_cents:int", "claimed_cents:int"
)
summary = commands.delegate(scouting_summary, "window")

COMMANDS = commands.registry(
    "scouting",
    ("catalogue", "Positions, weights, signing threshold.", catalogue),
    ("players", "Scouted players (manager).", list_players),
    ("add", "Add a scouted player (manager).", add),
    ("consent", "Record guardian consent (manager).", consent),
    ("viewing", "Log a viewing (manager).", viewing),
    ("report", "File a graded report (manager).", report),
    ("expense", "Claim scout expenses (manager).", expense),
    ("summary", "Scouting summary (manager).", summary),
)
