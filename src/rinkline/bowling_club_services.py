"""Registration for the bowling club.

Lanes, bowlers, and balls are added here; game lifecycle
and frame recording live in ``bowling_club_reports`` and
are re-exported so existing imports keep working.
"""

from __future__ import annotations

from rinkline.bowling_club_domain import OIL_PATTERNS, handicap_pins
from rinkline.bowling_club_reports import bowler_position as bowler_position
from rinkline.bowling_club_reports import bowling_summary as bowling_summary
from rinkline.bowling_club_reports import cancel_game as cancel_game
from rinkline.bowling_club_reports import game_position as game_position
from rinkline.bowling_club_reports import lane_position as lane_position
from rinkline.bowling_club_reports import league_position as league_position
from rinkline.bowling_club_reports import record_frame as record_frame
from rinkline.bowling_club_reports import schedule_game as schedule_game
from rinkline.bowling_club_reports import series_position as series_position
from rinkline.bowling_club_reports import start_game as start_game
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def add_lane(store: Store, code: str, name: str, oil_pattern: str) -> Record:
    """Register a lane by its oil pattern."""
    if oil_pattern not in OIL_PATTERNS:
        raise ValidationError(f"oil_pattern must be one of {', '.join(OIL_PATTERNS)}")
    return store.add("bowl_lanes", code=code, name=name, oil_pattern=oil_pattern)


def add_bowler(store: Store, code: str, name: str, email: str, average_pins: int) -> Record:
    """Register a bowler at a stated average."""
    handicap_pins(average_pins)
    return store.add("bowl_bowlers", code=code, name=name, email=email, average_pins=average_pins)


def add_shoes(store: Store, code: str, size_tenths: int) -> Record:
    """Register hire shoes by size in tenths."""
    return store.add("bowl_shoes", code=code, size_tenths=size_tenths)


def add_league(store: Store, code: str, name: str, starts_at: str) -> Record:
    """Register a league from its first night."""
    parse_ts(starts_at, "starts_at")
    return store.add("bowl_leagues", code=code, name=name, starts_at=starts_at)
