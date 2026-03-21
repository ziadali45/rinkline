"""Ham radio club: bands, licence ceilings, RST, contest points.

Rules unique to this slice:
- A frequency belongs to the band whose kilohertz edges hold
  it, a station transmits only under its licence ceiling, and
  the same callsign worked on one band and mode in a UTC day
  is a duplicate, counted in SQL inside the log transaction.
- RST digits sit in their scales with phone modes reporting
  the neutral tone, antenna lengths cut from the band centre,
  and a poor SWR measurement sidelines the antenna.
- Contest points follow band at the mode's basis-point share
  and settle from contacts inside the entry window; operator
  names make the station register manager-only, while logging
  and contest work are operator commands.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.ham_radio_club_domain import (
    ANTENNA_KINDS,
    ANTENNA_SPEC,
    BAND_NAMES,
    CONTACT_SPEC,
    ENTRY_SPEC,
    LICENCE_CLASSES,
    MODES,
    SPECS,
    STATION_SPEC,
    band_for_frequency,
    cancellation_refund_cents,
    contact_points,
    dipole_length_mm,
    entry_fee_cents,
    erp_watts,
    grid_ok,
    max_power_watts,
    power_share_bp,
    quarter_wave_mm,
    quote_ham_radio,
    readability_word,
    rst_ok,
    swr_tenths,
    swr_verdict,
    wavelength_mm,
)
from rinkline.ham_radio_club_services import (
    add_antenna,
    add_station,
    band_activity,
    enter_contest,
    ham_radio_summary,
    log_contact,
    measure_swr,
    settle_entry,
    station_position,
    withdraw_entry,
    worked_before,
)

__all__ = [
    "ANTENNA_KINDS",
    "ANTENNA_SPEC",
    "BAND_NAMES",
    "COMMANDS",
    "CONTACT_SPEC",
    "ENTRY_SPEC",
    "LICENCE_CLASSES",
    "MODES",
    "SPECS",
    "STATION_SPEC",
    "add_antenna",
    "add_station",
    "band_activity",
    "band_for_frequency",
    "cancellation_refund_cents",
    "contact_points",
    "dipole_length_mm",
    "enter_contest",
    "entry_fee_cents",
    "erp_watts",
    "grid_ok",
    "ham_radio_summary",
    "log_contact",
    "max_power_watts",
    "measure_swr",
    "power_share_bp",
    "quarter_wave_mm",
    "quote_ham_radio",
    "readability_word",
    "rst_ok",
    "settle_entry",
    "station_position",
    "swr_tenths",
    "swr_verdict",
    "wavelength_mm",
    "withdraw_entry",
    "worked_before",
]

catalogue = commands.catalogue_of(bands=BAND_NAMES, modes=MODES, licences=LICENCE_CLASSES)
list_stations = commands.lister("radio_stations", filters=("licence_class", "status"))
list_antennas = commands.lister(
    "radio_antennas", filters=("antenna_kind", "band", "status"), int_filters=("station_id",)
)
list_contacts = commands.lister(
    "radio_contacts",
    order="logged_at",
    filters=("band", "mode", "status"),
    int_filters=("station_id",),
)
list_entries = commands.lister(
    "radio_contest_entries", order="starts_at", filters=("status",), int_filters=("station_id",)
)
station_add = commands.delegate(
    add_station, "callsign", "operator_name", "licence_class", "grid_square"
)
station_suspend = commands.transitioner("radio_stations", "suspended")
station_reinstate = commands.transitioner("radio_stations", "active")
station_retire = commands.transitioner("radio_stations", "retired")
antenna_add = commands.delegate(
    add_antenna, "station_id:int", "antenna_kind", "band", "gain_dbi_tenths:int", "height_m:int"
)
swr = commands.delegate(measure_swr, "id:int", "forward_watts:int", "reflected_watts:int")
antenna_return = commands.transitioner("radio_antennas", "in_service")
antenna_retire = commands.transitioner("radio_antennas", "retired")
contact = commands.delegate(
    log_contact,
    "station_id:int",
    "worked_callsign",
    "mode",
    "frequency_khz:int",
    "power_watts:int",
    "rst_sent:int",
    "rst_received:int",
    "logged_at",
)
qsl_send = commands.transitioner("radio_contacts", "qsl_sent")
qsl_confirm = commands.transitioner("radio_contacts", "confirmed")
contact_void = commands.transitioner("radio_contacts", "void")
contest_enter = commands.delegate(
    enter_contest, "station_id:int", "contest_code", "starts_at", "ends_at"
)
contest_settle = commands.delegate(settle_entry, "id:int")
contest_withdraw = commands.delegate(withdraw_entry, "id:int", "withdrawn_at")
position = commands.delegate(station_position, "id:int")
worked = commands.delegate(worked_before, "station_id:int", "worked_callsign")
quote = commands.calculator(quote_ham_radio, "licence_class", "frequency_khz:int", "mode")
bands = commands.delegate(band_activity, "id:int")
summary = commands.delegate(ham_radio_summary, "window")

COMMANDS = commands.registry(
    "hamradio",
    ("catalogue", "Bands, modes, and licence classes.", catalogue),
    ("quote", "Power ceiling, band, dipole length, and points.", quote),
    ("stations", "Stations with operator names (manager).", list_stations),
    ("antennas", "Antennas with SWR readings (manager).", list_antennas),
    ("contacts", "Contact log with callsigns (manager).", list_contacts),
    ("entries", "Contest entries and fees (manager).", list_entries),
    ("position", "Station contacts and points (manager).", position),
    ("worked", "Contacts with one callsign (manager).", worked),
    ("band-activity", "Contacts and points per band (manager).", bands),
    ("summary", "Ham radio summary (manager).", summary),
    ("station-add", "Register a station by licence class.", station_add),
    ("station-suspend", "Suspend a station.", station_suspend),
    ("station-reinstate", "Reinstate a suspended station.", station_reinstate),
    ("station-retire", "Retire a station callsign.", station_retire),
    ("antenna-add", "Register an antenna cut for its band.", antenna_add),
    ("swr", "Measure an antenna standing wave ratio.", swr),
    ("antenna-return", "Return an antenna to service.", antenna_return),
    ("antenna-retire", "Retire an antenna.", antenna_retire),
    ("contact", "Log a contact at a stated frequency.", contact),
    ("qsl-send", "Send a QSL card for a contact.", qsl_send),
    ("qsl-confirm", "Confirm a contact by QSL.", qsl_confirm),
    ("contact-void", "Void a mistaken contact.", contact_void),
    ("contest-enter", "Enter a contest window.", contest_enter),
    ("contest-settle", "Settle points inside the window.", contest_settle),
    ("contest-withdraw", "Withdraw an entry for a ladder refund.", contest_withdraw),
)
