"""Astronomy club: telescopes, observing nights, and loans.

Rules unique to this slice:
- Magnification is computed from focal lengths and refused past
  twice the aperture; an object fainter than the glass's limiting
  magnitude under the night's Bortle sky cannot be recorded.
- The go/no-go word is computed from cloud, moon, and wind
  shares, never chosen, so a clouded night cannot file as a go.
- Loans price by nights and aperture class, one observer holds
  at most two telescopes, and the telescope moves with the loan.
- Observer names, emails, and loan fees are sensitive: registers,
  positions, and the summary need a manager. Recording
  observations and returns is operator work; catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.astronomy_club_domain import (
    EYEPIECE_SPEC,
    NIGHT_SPEC,
    OBJECT_KINDS,
    OBSERVER_SPEC,
    SPECS,
    TELESCOPE_KINDS,
    TELESCOPE_SPEC,
    basis_points,
    exit_pupil_tenths_mm,
    limiting_magnitude_tenths,
    loan_fee_cents,
    magnification,
    max_useful_magnification,
    night_go,
    seeing_class,
)
from rinkline.astronomy_club_services import (
    astronomy_summary,
    loan_telescope,
    night_position,
    quote_astronomy,
    record_observation,
    return_telescope,
    schedule_night,
    telescopes_due,
)

__all__ = [
    "EYEPIECE_SPEC",
    "NIGHT_SPEC",
    "OBJECT_KINDS",
    "OBSERVER_SPEC",
    "SPECS",
    "TELESCOPE_KINDS",
    "TELESCOPE_SPEC",
    "astronomy_summary",
    "basis_points",
    "exit_pupil_tenths_mm",
    "limiting_magnitude_tenths",
    "loan_fee_cents",
    "loan_telescope",
    "magnification",
    "max_useful_magnification",
    "night_go",
    "night_position",
    "quote_astronomy",
    "record_observation",
    "return_telescope",
    "schedule_night",
    "seeing_class",
    "telescopes_due",
]

# -- CLI layer -------------------------------------------------------
astro_catalogue = commands.catalogue_of(telescope_kinds=TELESCOPE_KINDS, object_kinds=OBJECT_KINDS)
astro_quote = commands.calculator(
    quote_astronomy, "aperture_mm:int", "focal_mm:int", "eyepiece_mm:int", "bortle:int"
)
astro_telescopes = commands.lister("astro_telescopes", order="code", filters=("kind", "status"))
astro_telescope_add = commands.creator(
    "astro_telescopes", ("code", "kind", "aperture_mm", "focal_mm", "serviced_at")
)
astro_eyepieces = commands.lister("astro_eyepieces", order="focal_mm", filters=("status",))
astro_eyepiece_add = commands.creator("astro_eyepieces", ("code", "focal_mm", "field_degrees"))
astro_observers = commands.lister("astro_observers", order="name", filters=("status",))
astro_observer_add = commands.creator("astro_observers", ("name", "email", "joined_at"))
astro_nights = commands.lister("astro_nights", order="starts_at", filters=("status",))
astro_night_add = commands.delegate(
    schedule_night,
    "title",
    "site_label",
    "starts_at:datestr",
    "ends_at:datestr",
    "bortle:int",
    "cloud_bp:int",
    "moon_bp:int",
    "wind_kmh:int",
)
astro_night_held = commands.transitioner("astro_nights", "held")
astro_observation_record = commands.delegate(
    record_observation,
    "night_id:int",
    "telescope_id:int",
    "eyepiece_id:int",
    "observer_id:int",
    "object_name",
    "object_kind",
    "magnitude_tenths:int",
    "seeing_tenths:int",
    "observed_at:datestr",
)
astro_observations = commands.lister(
    "astro_observations",
    order="observed_at",
    filters=("object_kind", "status"),
    int_filters=("night_id",),
)
astro_loan = commands.delegate(
    loan_telescope, "telescope_id:int", "observer_id:int", "starts_at:datestr", "due_at:datestr"
)
astro_loans = commands.lister("astro_loans", order="due_at", filters=("status",))
astro_loan_return = commands.delegate(return_telescope, "loan_id:int", "returned_at:datestr")
astro_telescopes_due = commands.delegate(telescopes_due, "at:date", "within_days:int=90")
astro_position = commands.delegate(night_position, "night_id:int")
astro_summary_cmd = commands.delegate(astronomy_summary, "window")

COMMANDS = commands.registry(
    "astronomy",
    ("catalogue", "Telescope and object kinds.", astro_catalogue),
    ("quote", "Magnification and limiting magnitude.", astro_quote),
    ("telescopes", "Telescope register (manager).", astro_telescopes),
    ("telescope-add", "Register a telescope (manager).", astro_telescope_add),
    ("eyepieces", "Eyepiece register (manager).", astro_eyepieces),
    ("eyepiece-add", "Register an eyepiece (manager).", astro_eyepiece_add),
    ("observers", "Observer register (manager).", astro_observers),
    ("observer-add", "Register an observer (manager).", astro_observer_add),
    ("nights", "Observing night register (manager).", astro_nights),
    ("night-add", "Schedule an observing night (manager).", astro_night_add),
    ("night-held", "Mark a night held.", astro_night_held),
    ("observation-record", "Record an observation.", astro_observation_record),
    ("observations", "Observation register (manager).", astro_observations),
    ("loan", "Loan a telescope (manager).", astro_loan),
    ("loans", "Loan register (manager).", astro_loans),
    ("loan-return", "Return a telescope.", astro_loan_return),
    ("telescopes-due", "Telescope services lapsing soon (manager).", astro_telescopes_due),
    ("position", "One night's observations (manager).", astro_position),
    ("summary", "Astronomy summary over a window (manager).", astro_summary_cmd),
)
