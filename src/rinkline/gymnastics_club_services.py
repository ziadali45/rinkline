"""Registration for the gymnastics club.

Apparatus, gymnasts, and teams are added here; meet
lifecycle and routine recording live in
``gymnastics_club_reports`` and are re-exported so existing
imports keep working. Caps and specs stay in domain.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.gymnastics_club_domain import APPARATUS, LEVELS
from rinkline.gymnastics_club_reports import apparatus_position as apparatus_position
from rinkline.gymnastics_club_reports import enter_meet as enter_meet
from rinkline.gymnastics_club_reports import entry_position as entry_position
from rinkline.gymnastics_club_reports import finish_meet as finish_meet
from rinkline.gymnastics_club_reports import gymnast_position as gymnast_position
from rinkline.gymnastics_club_reports import gymnastics_summary as gymnastics_summary
from rinkline.gymnastics_club_reports import medal_table as medal_table
from rinkline.gymnastics_club_reports import meet_position as meet_position
from rinkline.gymnastics_club_reports import record_routine as record_routine
from rinkline.gymnastics_club_reports import schedule_meet as schedule_meet
from rinkline.gymnastics_club_reports import start_meet as start_meet
from rinkline.gymnastics_club_reports import team_position as team_position
from rinkline.gymnastics_club_reports import withdraw_entry as withdraw_entry
from rinkline.store import Record, Store


def add_apparatus(
    store: Store, code: str, name: str, apparatus_kind: str, mat_thickness_mm: int
) -> Record:
    """Register one piece of apparatus with its landing mat."""
    if apparatus_kind not in APPARATUS:
        raise ValidationError(f"apparatus_kind must be one of {', '.join(APPARATUS)}")
    return store.add(
        "gym_apparatus",
        code=code,
        name=name,
        apparatus_kind=apparatus_kind,
        mat_thickness_mm=mat_thickness_mm,
    )


def add_gymnast(store: Store, code: str, name: str, email: str, level: str) -> Record:
    """Register a gymnast at a stated competition level."""
    if level not in LEVELS:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}")
    return store.add("gym_gymnasts", code=code, name=name, email=email, level=level)


def add_team(store: Store, code: str, name: str, level: str) -> Record:
    """Register a team; its gymnasts must match this level."""
    if level not in LEVELS:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}")
    return store.add("gym_teams", code=code, name=name, level=level)
