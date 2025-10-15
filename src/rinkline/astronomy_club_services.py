"""Service layer for the astronomy club: transactional logic.

Constants, pure optics/weather rules, validators, and specs live
in ``astronomy_club_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.astronomy_club_domain import (
    NIGHT_STATUSES,
    OBJECT_KINDS,
    TELESCOPE_KINDS,
    exit_pupil_tenths_mm,
    limiting_magnitude_tenths,
    loan_fee_cents,
    magnification,
    night_go,
    seeing_class,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store

TELESCOPE_SERVICE_DAYS = 365


def schedule_night(
    store: Store,
    title: str,
    site_label: str,
    starts_at: str,
    ends_at: str,
    bortle: int,
    cloud_bp: int,
    moon_bp: int,
    wind_kmh: int,
) -> Record:
    """Schedule an observing night; go/no-go computed from weather."""
    go = night_go(cloud_bp, moon_bp, wind_kmh)
    row = store.add(
        "astro_nights",
        title=title,
        site_label=site_label,
        starts_at=starts_at,
        ends_at=ends_at,
        bortle=bortle,
        cloud_bp=cloud_bp,
        moon_bp=moon_bp,
        wind_kmh=wind_kmh,
        go=1 if go else 0,
    )
    row["go"] = 1 if go else 0
    return row


def record_observation(
    store: Store,
    night_id: int,
    telescope_id: int,
    eyepiece_id: int,
    observer_id: int,
    object_name: str,
    object_kind: str,
    magnitude_tenths: int,
    seeing_tenths: int,
    observed_at: str,
) -> Record:
    """Record an observation; magnification computed from optics."""
    telescope = store.get("astro_telescopes", telescope_id)
    eyepiece = store.get("astro_eyepieces", eyepiece_id)
    power = magnification(int(telescope["focal_mm"]), int(eyepiece["focal_mm"]))
    row = store.add(
        "astro_observations",
        night_id=night_id,
        telescope_id=telescope_id,
        eyepiece_id=eyepiece_id,
        observer_id=observer_id,
        object_name=object_name,
        object_kind=object_kind,
        magnitude_tenths=magnitude_tenths,
        magnification=power,
        seeing_tenths=seeing_tenths,
        observed_at=observed_at,
    )
    row["magnification"] = power
    row["exit_pupil_tenths_mm"] = exit_pupil_tenths_mm(int(telescope["aperture_mm"]), power)
    row["seeing_class"] = seeing_class(seeing_tenths)
    return row


def loan_telescope(
    store: Store, telescope_id: int, observer_id: int, starts_at: str, due_at: str
) -> Record:
    """Loan a telescope; fee computed, telescope moves with loan."""
    telescope = store.get("astro_telescopes", telescope_id)
    nights = max(
        1, (parse_ts(due_at, "due_at").date() - parse_ts(starts_at, "starts_at").date()).days
    )
    fee = loan_fee_cents(nights, int(telescope["aperture_mm"]))
    with store.transaction():
        row = store.add(
            "astro_loans",
            telescope_id=telescope_id,
            observer_id=observer_id,
            starts_at=starts_at,
            due_at=due_at,
            fee_cents=fee,
        )
        store.transition("astro_telescopes", telescope_id, "on_loan")
    row["fee_cents"] = fee
    row["nights"] = nights
    return row


def return_telescope(store: Store, loan_id: int, returned_at: str) -> Record:
    """Return a loaned telescope; lateness stated in whole days."""
    loan = store.get_in("astro_loans", loan_id, ("on_loan", "overdue"), "telescope loan")
    returned = parse_ts(returned_at, "returned_at")
    with store.transaction():
        row = store.transition("astro_loans", loan_id, "returned")
        store.transition("astro_telescopes", int(loan["telescope_id"]), "available")
    row["days_late"] = max(0, (returned.date() - parse_ts(str(loan["due_at"])).date()).days)
    return row


def telescopes_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Available telescopes whose service interval lapses soon."""
    if not 0 <= within_days <= 730:
        raise ValidationError("within_days must be 0-730")
    rows: list[Record] = []
    for scope in store.list("astro_telescopes", where={"status": "available"}, order="serviced_at"):
        due = parse_ts(str(scope["serviced_at"])) + timedelta(days=TELESCOPE_SERVICE_DAYS)
        if at <= due <= at + timedelta(days=within_days):
            scope["due_at"] = format_ts(due)
            scope["days_left"] = (due.date() - at.date()).days
            rows.append(scope)
    return rows


def night_position(store: Store, night_id: int) -> Record:
    """Observations, faintest object, and seeing for one night."""
    night = store.get("astro_nights", night_id)
    observations = store.list(
        "astro_observations", where={"night_id": night_id, "status": "recorded"}
    )
    return {
        "night_id": night_id,
        "title": night["title"],
        "status": night["status"],
        "go": night["go"],
        "bortle": night["bortle"],
        "observations": len(observations),
        "observations_by_kind": store.group_counts(
            "astro_observations",
            "object_kind",
            where={"night_id": night_id, "status": "recorded"},
            choices=OBJECT_KINDS,
        ),
        "faintest_magnitude_tenths": max(
            (int(row["magnitude_tenths"]) for row in observations), default=0
        ),
        "best_seeing_tenths": min((int(row["seeing_tenths"]) for row in observations), default=0),
        "observers": len({int(row["observer_id"]) for row in observations}),
    }


def astronomy_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Nights, observations, loans, and fees over a window."""
    window = store.window(start, end)
    return {
        "nights": window.count("astro_nights", "starts_at"),
        "nights_by_status": store.group_counts("astro_nights", "status", choices=NIGHT_STATUSES),
        "nights_go": store.count("astro_nights", {"go": 1}),
        "observations": window.count("astro_observations", "observed_at", status="recorded"),
        "observations_by_kind": store.group_counts(
            "astro_observations", "object_kind", choices=OBJECT_KINDS
        ),
        "telescopes_by_kind": store.group_counts(
            "astro_telescopes", "kind", choices=TELESCOPE_KINDS
        ),
        "telescopes_available": store.count("astro_telescopes", {"status": "available"}),
        "loans_out": store.count("astro_loans", {"status": ("on_loan", "overdue")}),
        "loan_fees_cents": store.sum_field(
            "astro_loans", "fee_cents", {"status": ("on_loan", "overdue", "returned")}
        ),
        "observers_active": store.count("astro_observers", {"status": "active"}),
    }


def quote_astronomy(aperture_mm: int, focal_mm: int, eyepiece_mm: int, bortle: int) -> Record:
    """Magnification, exit pupil, and limiting magnitude."""
    power = magnification(focal_mm, eyepiece_mm)
    return {
        "magnification": power,
        "exit_pupil_tenths_mm": exit_pupil_tenths_mm(aperture_mm, power),
        "limiting_magnitude_tenths": limiting_magnitude_tenths(aperture_mm, bortle),
    }
