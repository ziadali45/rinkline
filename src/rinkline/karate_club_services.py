"""Registration for the karate club.

Mats, karateka, and kit are added here; bout lifecycle,
kata, and grading records live in ``karate_club_reports``
and are re-exported so existing imports keep working.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.karate_club_domain import GRADES
from rinkline.karate_club_reports import bout_position as bout_position
from rinkline.karate_club_reports import cancel_bout as cancel_bout
from rinkline.karate_club_reports import dojo_position as dojo_position
from rinkline.karate_club_reports import finish_bout as finish_bout
from rinkline.karate_club_reports import grade_position as grade_position
from rinkline.karate_club_reports import karate_summary as karate_summary
from rinkline.karate_club_reports import karateka_position as karateka_position
from rinkline.karate_club_reports import record_grading as record_grading
from rinkline.karate_club_reports import record_kata as record_kata
from rinkline.karate_club_reports import record_score as record_score
from rinkline.karate_club_reports import schedule_bout as schedule_bout
from rinkline.karate_club_reports import start_bout as start_bout
from rinkline.karate_club_reports import technique_position as technique_position
from rinkline.store import Record, Store


def add_dojo(store: Store, code: str, name: str, tatami_count: int) -> Record:
    """Register a dojo by its tatami count."""
    return store.add("kar_dojos", code=code, name=name, tatami_count=tatami_count)


def add_karateka(store: Store, code: str, name: str, email: str, grade: str) -> Record:
    """Register a karateka at a stated grade."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return store.add("kar_karateka", code=code, name=name, email=email, grade=grade)
