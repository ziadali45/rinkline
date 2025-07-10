"""Film location hire: the rink as a shooting set.

Rules unique to this slice:
- A shoot books one named area (ice, lobby, roof, car park) for
  an explicit window. Two live shoots may not overlap in the
  same area: a film crew and a wedding video cannot both own
  the lobby, and the clash is checked inside the creating
  transaction against bound timestamps.
- Hire is priced by the shoot day: each started twelve hours is
  a day at the daily fee, and a crew past fifty heads adds a
  quarter again, because fifty people need marshals, toilets,
  and a second fire exit kept clear. The quote is computed here
  from the window, crew, and fee, never typed onto the row.
- A deposit of thirty percent, rounded up to the cent, must be
  recorded before the shoot can move from enquiry to booked.
  Payments may not pass the quoted hire plus assessed damage:
  the production does not bank credit with the rink.
- Power is contracted in tenths of a kilowatt. Readings are
  logged during the shoot; a reading past the contracted draw
  is flagged in the position, and three over-draw readings add
  a flat excess charge to what wrapping must settle, because the
  plant room noticed even if the gaffer did not.
- Damage is assessed as its own row with a description and exact
  cents, settled or waived by a manager. Wrapping needs the
  window over, the hire paid, and no assessed damage open, so
  the set is struck only once the rink is whole.
- Cancelling inside seven days of the start forfeits the
  deposit actually paid; earlier, the whole deposit is due back.
  The refund figure is computed from the explicit cancel stamp.
- Production contacts and money are sensitive: payments, damage,
  positions, and the summary need a manager; the shoot list
  stays viewer-safe without contact details in the summary.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.film_location_services import (
    AREAS,
    DAMAGE_SPEC,
    DAMAGE_STATUSES,
    DEPOSIT_BASIS_POINTS,
    EXCESS_CHARGE_CENTS,
    LARGE_CREW_BASIS_POINTS,
    LARGE_CREW_HEADS,
    LATE_CANCEL_DAYS,
    MAX_CREW,
    MAX_POWER_TENTHS_KW,
    OVER_DRAW_READINGS,
    PAYMENT_SPEC,
    POWER_SPEC,
    SHOOT_DAY_HOURS,
    SHOOT_SPEC,
    SHOOT_STATUSES,
    SPECS,
    book_shoot,
    cancel_refund_cents,
    cancel_shoot,
    deposit_cents,
    film_summary,
    hire_cents,
    log_power,
    pay_shoot,
    quote_shoot,
    shoot_days,
    shoot_position,
    wrap_shoot,
)

__all__ = (
    "AREAS",
    "COMMANDS",
    "DAMAGE_SPEC",
    "DAMAGE_STATUSES",
    "DEPOSIT_BASIS_POINTS",
    "EXCESS_CHARGE_CENTS",
    "LARGE_CREW_BASIS_POINTS",
    "LARGE_CREW_HEADS",
    "LATE_CANCEL_DAYS",
    "MAX_CREW",
    "MAX_POWER_TENTHS_KW",
    "OVER_DRAW_READINGS",
    "PAYMENT_SPEC",
    "POWER_SPEC",
    "SHOOT_DAY_HOURS",
    "SHOOT_SPEC",
    "SHOOT_STATUSES",
    "SPECS",
    "book",
    "book_shoot",
    "cancel",
    "cancel_refund_cents",
    "cancel_shoot",
    "catalogue",
    "create",
    "damage_add",
    "damage_settle",
    "damage_waive",
    "deposit_cents",
    "film_summary",
    "hire_cents",
    "list_damage",
    "list_shoots",
    "log_power",
    "pay",
    "pay_shoot",
    "position",
    "power_log",
    "quote",
    "quote_shoot",
    "shoot_days",
    "shoot_position",
    "start",
    "summary",
    "wrap",
    "wrap_shoot",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    shoot_day_hours=SHOOT_DAY_HOURS,
    large_crew_heads=LARGE_CREW_HEADS,
    deposit_basis_points=DEPOSIT_BASIS_POINTS,
    excess_charge_cents=EXCESS_CHARGE_CENTS,
    late_cancel_days=LATE_CANCEL_DAYS,
    areas=AREAS,
)
list_shoots = commands.lister("film_shoots", order="starts_at", filters=("status", "area"))
create = commands.creator(
    "film_shoots",
    (
        "production_company",
        "contact_email",
        "area",
        "starts_at",
        "ends_at",
        "crew_size",
        "daily_fee_cents",
        "contracted_power_tenths_kw",
    ),
)
quote = commands.delegate(quote_shoot, "id:int")
position = commands.delegate(shoot_position, "id:int")
pay = commands.delegate(pay_shoot, "id:int", "amount_cents:int", "paid_at", "method", "@actor")
book = commands.delegate(book_shoot, "id:int")
start = commands.transitioner("film_shoots", "shooting")
cancel = commands.delegate(cancel_shoot, "id:int", "cancelled_at")
wrap = commands.delegate(wrap_shoot, "id:int", "at")
damage_add = commands.creator(
    "film_damage", ("shoot_id", "reported_at", "description", "assessed_cents")
)
list_damage = commands.lister(
    "film_damage", order="reported_at", filters=("status",), int_filters=("shoot_id",)
)
damage_settle = commands.transitioner("film_damage", "settled")
damage_waive = commands.transitioner("film_damage", "waived")
power_log = commands.delegate(
    log_power, "shoot_id:int", "recorded_at", "draw_tenths_kw:int", "@actor"
)
summary = commands.delegate(film_summary, "window")

COMMANDS = commands.registry(
    "filmhire",
    ("catalogue", "Film hire pricing rules.", catalogue),
    ("shoots", "Film shoots by area.", list_shoots),
    ("create", "Open a shoot enquiry (manager).", create),
    ("quote", "Computed hire and deposit (manager).", quote),
    ("position", "One shoot's position (manager).", position),
    ("pay", "Record a production payment (manager).", pay),
    ("book", "Book once the deposit is paid (manager).", book),
    ("start", "Start a booked shoot (manager).", start),
    ("cancel", "Cancel a shoot; deposit by notice (manager).", cancel),
    ("wrap", "Wrap a settled shoot (manager).", wrap),
    ("damage-add", "Assess shoot damage (manager).", damage_add),
    ("damage", "Damage assessments (manager).", list_damage),
    ("damage-settle", "Settle a damage assessment (manager).", damage_settle),
    ("damage-waive", "Waive a damage assessment (manager).", damage_waive),
    ("power-log", "Log a power draw reading.", power_log),
    ("summary", "Film hire summary (manager).", summary),
)
