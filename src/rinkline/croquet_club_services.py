"""Registration for the croquet club.

Lawns, players, and mallets are added here; match
lifecycle and turn recording live in
``croquet_club_reports`` and are re-exported so existing
imports keep working.
"""

from __future__ import annotations

from rinkline.croquet_club_domain import SURFACES, bisques_for
from rinkline.croquet_club_reports import cancel_match as cancel_match
from rinkline.croquet_club_reports import croquet_summary as croquet_summary
from rinkline.croquet_club_reports import finish_match as finish_match
from rinkline.croquet_club_reports import lawn_position as lawn_position
from rinkline.croquet_club_reports import player_position as player_position
from rinkline.croquet_club_reports import record_turn as record_turn
from rinkline.croquet_club_reports import schedule_match as schedule_match
from rinkline.croquet_club_reports import start_match as start_match
from rinkline.croquet_club_reports import take_bisque as take_bisque
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def add_lawn(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a six-hoop lawn by its surface."""
    if surface not in SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(SURFACES)}")
    return store.add("croquet_lawns", code=code, name=name, surface=surface, hoops_count=6)


def add_player(store: Store, code: str, name: str, email: str, handicap: int) -> Record:
    """Register a player at a stated handicap."""
    bisques_for(handicap, handicap)  # range check, stated once
    return store.add("croquet_players", code=code, name=name, email=email, handicap=handicap)
