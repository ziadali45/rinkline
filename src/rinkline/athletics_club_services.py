"""Registration for the athletics club.

Tracks, athletes, and teams are added here; meet
lifecycle and result recording live in
``athletics_club_reports`` and are re-exported so existing
imports keep working.
"""

from __future__ import annotations

from rinkline.athletics_club_domain import CATEGORIES, SURFACES
from rinkline.athletics_club_reports import athlete_position as athlete_position
from rinkline.athletics_club_reports import athletics_summary as athletics_summary
from rinkline.athletics_club_reports import enter_event as enter_event
from rinkline.athletics_club_reports import event_position as event_position
from rinkline.athletics_club_reports import finish_meet as finish_meet
from rinkline.athletics_club_reports import meet_position as meet_position
from rinkline.athletics_club_reports import qualifying_position as qualifying_position
from rinkline.athletics_club_reports import record_result as record_result
from rinkline.athletics_club_reports import record_start as record_start
from rinkline.athletics_club_reports import schedule_meet as schedule_meet
from rinkline.athletics_club_reports import start_meet as start_meet
from rinkline.athletics_club_reports import track_position as track_position
from rinkline.athletics_club_reports import withdraw_entry as withdraw_entry
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def add_track(store: Store, code: str, name: str, lanes: int, surface: str) -> Record:
    """Register a track by lanes and surface."""
    if surface not in SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(SURFACES)}")
    return store.add("ath_tracks", code=code, name=name, lanes=lanes, surface=surface)


def add_athlete(store: Store, code: str, name: str, email: str, category: str) -> Record:
    """Register an athlete in a stated age category."""
    if category not in CATEGORIES:
        raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}")
    return store.add("ath_athletes", code=code, name=name, email=email, category=category)
