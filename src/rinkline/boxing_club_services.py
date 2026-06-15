"""Registration for the boxing club.

Rings, boxers, and gloves are added here; bout lifecycle
and round scoring live in ``boxing_club_reports`` and are
re-exported so existing imports keep working.
"""

from __future__ import annotations

from rinkline.boxing_club_domain import GLOVE_SIZES, weight_class
from rinkline.boxing_club_reports import bout_position as bout_position
from rinkline.boxing_club_reports import boxer_position as boxer_position
from rinkline.boxing_club_reports import boxing_summary as boxing_summary
from rinkline.boxing_club_reports import cancel_bout as cancel_bout
from rinkline.boxing_club_reports import class_position as class_position
from rinkline.boxing_club_reports import medical_position as medical_position
from rinkline.boxing_club_reports import record_medical as record_medical
from rinkline.boxing_club_reports import ring_position as ring_position
from rinkline.boxing_club_reports import schedule_bout as schedule_bout
from rinkline.boxing_club_reports import score_round as score_round
from rinkline.boxing_club_reports import start_bout as start_bout
from rinkline.boxing_club_reports import stop_bout as stop_bout
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def add_ring(store: Store, code: str, name: str, canvas_cm: int) -> Record:
    """Register a ring by its canvas size."""
    return store.add("box_rings", code=code, name=name, canvas_cm=canvas_cm)


def add_boxer(store: Store, code: str, name: str, email: str, bodyweight_grams: int) -> Record:
    """Register a boxer; the class follows the stated bodyweight."""
    return store.add(
        "box_boxers",
        weight_class=weight_class(bodyweight_grams),
        bodyweight_grams=bodyweight_grams,
        email=email,
        name=name,
        code=code,
    )


def add_gloves(store: Store, code: str, weight_ounces: int) -> Record:
    """Register a pair of gloves at a recognised weight."""
    if weight_ounces not in GLOVE_SIZES:
        raise ValidationError(f"weight_ounces must be one of {GLOVE_SIZES}")
    return store.add("box_gloves", code=code, weight_ounces=weight_ounces)
