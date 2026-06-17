"""Registration for the squash club.

Courts, players, and rackets are added here; match
lifecycle and game recording live in
``squash_club_reports`` and are re-exported so existing
imports keep working.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.squash_club_domain import COURT_KINDS, COURT_WIDTH_MM, GRADES, TIN_HEIGHT_MM
from rinkline.squash_club_reports import cancel_squash_match as cancel_squash_match
from rinkline.squash_club_reports import court_position as court_position
from rinkline.squash_club_reports import player_position as player_position
from rinkline.squash_club_reports import record_appeal as record_appeal
from rinkline.squash_club_reports import record_game as record_game
from rinkline.squash_club_reports import schedule_match as schedule_match
from rinkline.squash_club_reports import squash_summary as squash_summary
from rinkline.squash_club_reports import start_match as start_match
from rinkline.store import Record, Store


def add_court(store: Store, code: str, name: str, court_kind: str) -> Record:
    """Register a court; tin and width follow the court kind."""
    if court_kind not in COURT_KINDS:
        raise ValidationError(f"court_kind must be one of {', '.join(COURT_KINDS)}")
    return store.add(
        "squash_courts",
        code=code,
        name=name,
        court_kind=court_kind,
        tin_height_mm=TIN_HEIGHT_MM[court_kind],
        width_mm=COURT_WIDTH_MM[court_kind],
    )


def add_player(store: Store, code: str, name: str, email: str, rating: int, grade: str) -> Record:
    """Register a player by rating and pennant grade."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return store.add(
        "squash_players", code=code, name=name, email=email, rating=rating, grade=grade
    )


def add_racket(
    store: Store,
    code: str,
    owner_name: str,
    head_area_sq_cm: int,
    length_mm: int,
    string_tension_lb: int,
) -> Record:
    """Register a racket; head and frame legality is on the row."""
    return store.add(
        "squash_rackets",
        code=code,
        owner_name=owner_name,
        head_area_sq_cm=head_area_sq_cm,
        length_mm=length_mm,
        string_tension_lb=string_tension_lb,
    )
