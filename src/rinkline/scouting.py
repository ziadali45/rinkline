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

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.scouting_domain import CONSENT_DAYS as CONSENT_DAYS
from rinkline.scouting_domain import CONSENT_SPEC as CONSENT_SPEC
from rinkline.scouting_domain import EXPENSE_SPEC as EXPENSE_SPEC
from rinkline.scouting_domain import MIN_VIEWINGS_TO_SIGN as MIN_VIEWINGS_TO_SIGN
from rinkline.scouting_domain import PLAYER_SPEC as PLAYER_SPEC
from rinkline.scouting_domain import POSITIONS as POSITIONS
from rinkline.scouting_domain import RECOMMENDATIONS as RECOMMENDATIONS
from rinkline.scouting_domain import REPORT_SPEC as REPORT_SPEC
from rinkline.scouting_domain import SIGN_THRESHOLD_BPS as SIGN_THRESHOLD_BPS
from rinkline.scouting_domain import SPECS as SPECS
from rinkline.scouting_domain import VIEWING_SPEC as VIEWING_SPEC
from rinkline.scouting_domain import WEIGHTS_BPS as WEIGHTS_BPS
from rinkline.scouting_domain import composite_bps as composite_bps
from rinkline.scouting_domain import consent_expires_at as consent_expires_at
from rinkline.scouting_domain import grade_band as grade_band
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def add_player(store: Store, player_name: str, position: str, birth_year: int, club: str) -> Record:
    """Add a scouted player to the watching register."""
    return store.add(
        "scouted_players",
        player_name=player_name,
        position=position,
        birth_year=birth_year,
        club=club,
    )


def record_consent(store: Store, player_id: int, guardian_name: str, granted_at: str) -> Record:
    """Record guardian consent with its season expiry attached."""
    parse_ts(granted_at, "granted_at")
    store.get("scouted_players", player_id)
    entry = store.add(
        "scouting_consents",
        player_id=player_id,
        guardian_name=guardian_name,
        granted_at=granted_at,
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
        entry = store.add(
            "scout_viewings",
            player_id=player_id,
            scout_name=scout_name,
            viewed_at=viewed_at,
            game_label=game_label,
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
        entry = store.add(
            "scout_reports",
            player_id=player_id,
            scout_name=scout_name,
            reported_at=reported_at,
            skating_bps=skating_bps,
            puck_skill_bps=puck_skill_bps,
            hockey_sense_bps=hockey_sense_bps,
            compete_bps=compete_bps,
            composite_bps=composite,
            recommendation=recommendation,
        )
        if recommendation == "sign" and player["status"] == "watching":
            store.patch("scouted_players", player_id, status="recommended")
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
    entry = store.add(
        "scout_expenses",
        scout_name=scout_name,
        trip_label=trip_label,
        claimed_at=claimed_at,
        budget_cents=budget_cents,
        claimed_cents=claimed_cents,
    )
    entry["budget_remaining_cents"] = budget_cents - claimed_cents
    return entry


def scouting_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Viewings, reports, and expenses over a window."""
    w = store.window(start, end)
    return {
        "players_watching": store.count("scouted_players", {"status": "watching"}),
        "players_recommended": store.count("scouted_players", {"status": "recommended"}),
        "viewings": w.count("scout_viewings", "viewed_at"),
        "reports": w.count("scout_reports", "reported_at"),
        "sign_recommendations": w.count("scout_reports", "reported_at", recommendation="sign"),
        "expenses_claimed_cents": w.total("scout_expenses", "claimed_cents", "claimed_at"),
        "players_by_position": w.groups("scouted_players", "position", POSITIONS),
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
