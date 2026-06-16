"""Domain layer for ham_radio_club.

Constants and rules: amateur bands in kilohertz, licence
power ceilings, RST reports, antenna lengths and standing
wave ratios, contest points, entry fees, validators, and
specs. The transactional half lives in
``ham_radio_club_services``.
"""

from __future__ import annotations

from rinkline.ham_radio_club_scoring import ANTENNA_KINDS as ANTENNA_KINDS
from rinkline.ham_radio_club_scoring import BAND_NAMES as BAND_NAMES
from rinkline.ham_radio_club_scoring import BAND_POINTS as BAND_POINTS
from rinkline.ham_radio_club_scoring import BANDS_KHZ as BANDS_KHZ
from rinkline.ham_radio_club_scoring import CALLSIGN_PATTERN as CALLSIGN_PATTERN
from rinkline.ham_radio_club_scoring import ENTRY_FEE_CENTS as ENTRY_FEE_CENTS
from rinkline.ham_radio_club_scoring import GRID_PATTERN as GRID_PATTERN
from rinkline.ham_radio_club_scoring import LICENCE_CLASSES as LICENCE_CLASSES
from rinkline.ham_radio_club_scoring import MAX_POWER_WATTS as MAX_POWER_WATTS
from rinkline.ham_radio_club_scoring import MODE_BP as MODE_BP
from rinkline.ham_radio_club_scoring import MODES as MODES
from rinkline.ham_radio_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.ham_radio_club_scoring import _check_antenna as _check_antenna
from rinkline.ham_radio_club_scoring import _check_contact as _check_contact
from rinkline.ham_radio_club_scoring import _check_entry as _check_entry
from rinkline.ham_radio_club_scoring import _check_station as _check_station
from rinkline.ham_radio_club_scoring import band_for_frequency as band_for_frequency
from rinkline.ham_radio_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.ham_radio_club_scoring import contact_points as contact_points
from rinkline.ham_radio_club_scoring import dipole_length_mm as dipole_length_mm
from rinkline.ham_radio_club_scoring import entry_fee_cents as entry_fee_cents
from rinkline.ham_radio_club_scoring import erp_watts as erp_watts
from rinkline.ham_radio_club_scoring import grid_ok as grid_ok
from rinkline.ham_radio_club_scoring import max_power_watts as max_power_watts
from rinkline.ham_radio_club_scoring import power_share_bp as power_share_bp
from rinkline.ham_radio_club_scoring import quarter_wave_mm as quarter_wave_mm
from rinkline.ham_radio_club_scoring import quote_ham_radio as quote_ham_radio
from rinkline.ham_radio_club_scoring import readability_word as readability_word
from rinkline.ham_radio_club_scoring import rst_ok as rst_ok
from rinkline.ham_radio_club_scoring import swr_tenths as swr_tenths
from rinkline.ham_radio_club_scoring import swr_verdict as swr_verdict
from rinkline.ham_radio_club_scoring import wavelength_mm as wavelength_mm
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, specs_of

STATION_SPEC = spec(
    "radio_stations",
    callsign=text(max_length=12, pattern=CALLSIGN_PATTERN),
    operator_name=text(max_length=80),
    licence_class=text(choices=LICENCE_CLASSES),
    max_power_watts=count(minimum=1, maximum=1_000),
    grid_square=text(max_length=6),
    status=status("active", ("active", "suspended", "retired")),
    unique=("callsign",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_check_station,
)
ANTENNA_SPEC = spec(
    "radio_antennas",
    station_id=ref(),
    antenna_kind=text(choices=ANTENNA_KINDS),
    band=text(choices=BAND_NAMES),
    length_mm=count(minimum=100, maximum=200_000),
    gain_dbi_tenths=count(minimum=0, maximum=300),
    height_m=count(minimum=1, maximum=100),
    swr_tenths=count(minimum=10, maximum=200, default=10),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_antenna,
)
CONTACT_SPEC = spec(
    "radio_contacts",
    station_id=ref(),
    worked_callsign=text(max_length=12, pattern=CALLSIGN_PATTERN),
    band=text(choices=BAND_NAMES),
    mode=text(choices=MODES),
    frequency_khz=count(minimum=1_000, maximum=500_000),
    power_watts=count(minimum=1, maximum=1_000),
    rst_sent=count(minimum=111, maximum=599),
    rst_received=count(minimum=111, maximum=599),
    points=count(minimum=0, maximum=100),
    logged_at=stamp(),
    status=status("logged", ("logged", "qsl_sent", "confirmed", "void")),
    transitions={"logged": ("qsl_sent", "void"), "qsl_sent": ("confirmed", "void")},
    validate=_check_contact,
)
ENTRY_SPEC = spec(
    "radio_contest_entries",
    station_id=ref(),
    contest_code=text(max_length=30),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    claimed_points=count(minimum=0, maximum=1_000_000, default=0),
    status=status("entered", ("entered", "settled", "withdrawn")),
    transitions={"entered": ("settled", "withdrawn")},
    validate=_check_entry,
)


SPECS = specs_of(STATION_SPEC, ANTENNA_SPEC, CONTACT_SPEC, ENTRY_SPEC)
