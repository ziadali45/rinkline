"""Domain layer for ham_radio_club.

Constants and rules: amateur bands in kilohertz, licence
power ceilings, RST reports, antenna lengths and standing
wave ratios, contest points, entry fees, validators, and
specs. The transactional half lives in
``ham_radio_club_services``.
"""

from __future__ import annotations

import re
from datetime import timedelta
from math import isqrt

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

LICENCE_CLASSES = ("foundation", "intermediate", "full")
MAX_POWER_WATTS = {"foundation": 25, "intermediate": 100, "full": 400}
MODES = ("ssb", "cw", "fm", "digital")
ANTENNA_KINDS = ("dipole", "yagi", "vertical", "loop", "beam")
# Band edges in kilohertz, low edge first; a frequency belongs
# to a band only inside both edges, never by nearest label.
BANDS_KHZ = {
    "160m": (1_800, 2_000),
    "80m": (3_500, 4_000),
    "40m": (7_000, 7_300),
    "20m": (14_000, 14_350),
    "15m": (21_000, 21_450),
    "10m": (28_000, 29_700),
    "6m": (50_000, 54_000),
    "2m": (144_000, 148_000),
    "70cm": (430_000, 440_000),
}
BAND_NAMES = tuple(BANDS_KHZ)
# Contest points per contact by band group, before mode share.
BAND_POINTS = {
    "160m": 3,
    "80m": 2,
    "40m": 1,
    "20m": 1,
    "15m": 2,
    "10m": 2,
    "6m": 4,
    "2m": 4,
    "70cm": 6,
}
MODE_BP = {"ssb": 10_000, "cw": 15_000, "fm": 5_000, "digital": 12_500}
ENTRY_FEE_CENTS = {"foundation": 500, "intermediate": 800, "full": 1_200}
REFUND_TIERS = ((24 * 14, 9_000), (24 * 3, 5_000), (24, 2_500))
CALLSIGN_PATTERN = r"[A-Z0-9]{1,3}[0-9][A-Z]{1,4}"
GRID_PATTERN = r"[A-R]{2}[0-9]{2}([A-Xa-x]{2})?"
_GRID = re.compile(GRID_PATTERN)


def band_for_frequency(frequency_khz: int) -> str:
    """Band whose edges contain a frequency, else a refusal."""
    for band, (low, high) in BANDS_KHZ.items():
        if low <= frequency_khz <= high:
            return band
    raise ValidationError(f"{frequency_khz} kHz sits outside every amateur band")


def max_power_watts(licence_class: str) -> int:
    """Power ceiling one licence class may transmit at."""
    try:
        return MAX_POWER_WATTS[licence_class]
    except KeyError:
        raise ValidationError(
            f"licence_class must be one of {', '.join(LICENCE_CLASSES)}"
        ) from None


def wavelength_mm(frequency_khz: int) -> int:
    """Wavelength in millimetres from kilohertz, exact division."""
    if frequency_khz < 1:
        raise ValidationError("frequency_khz must be positive")
    return 300_000_000 // frequency_khz


def dipole_length_mm(frequency_khz: int) -> int:
    """Half-wave dipole length in millimetres for a frequency."""
    return wavelength_mm(frequency_khz) // 2


def quarter_wave_mm(frequency_khz: int) -> int:
    """Quarter-wave vertical length in millimetres."""
    return wavelength_mm(frequency_khz) // 4


def rst_ok(rst: int, mode: str) -> bool:
    """Whether an RST report's digits sit in their scales.

    Readability runs one to five, strength and tone one to
    nine; phone modes report readability and strength only,
    so their tone digit stays at the neutral nine.
    """
    if mode not in MODES:
        raise ValidationError(f"mode must be one of {', '.join(MODES)}")
    readability, strength, tone = rst // 100, rst // 10 % 10, rst % 10
    if not 1 <= readability <= 5 or not 1 <= strength <= 9 or not 1 <= tone <= 9:
        return False
    return mode in ("cw", "digital") or tone == 9


def swr_tenths(forward_watts: int, reflected_watts: int) -> int:
    """Standing wave ratio in tenths from forward/reflected power.

    The reflection coefficient is the square root of the power
    ratio; integer square root on a scaled ratio keeps the
    verdict exact enough to gate an antenna without floats.
    """
    if forward_watts < 1 or reflected_watts < 0 or reflected_watts >= forward_watts:
        raise ValidationError("reflected power must sit below forward power")
    coeff_bp = isqrt(reflected_watts * 100_000_000 // forward_watts)
    return (10_000 + coeff_bp) * 10 // (10_000 - coeff_bp)


def swr_verdict(swr_tenths_value: int) -> str:
    """``good``, ``usable``, or ``poor`` from an SWR in tenths."""
    if swr_tenths_value < 10:
        raise ValidationError("swr cannot sit below unity")
    if swr_tenths_value <= 15:
        return "good"
    return "usable" if swr_tenths_value <= 25 else "poor"


def erp_watts(power_watts: int, gain_dbi_tenths: int) -> int:
    """Effective radiated power: gain doubles per three decibels."""
    if power_watts < 1 or gain_dbi_tenths < -100 or gain_dbi_tenths > 300:
        raise ValidationError("power and gain sit outside station range")
    doublings, remainder = divmod(gain_dbi_tenths, 30)
    scaled = power_watts * (1 << max(doublings, 0))
    if doublings < 0:
        scaled = power_watts // (1 << -doublings)
    return scaled * (10_000 + remainder * 250) // 10_000


def contact_points(band: str, mode: str) -> int:
    """Contest points one contact earns, band at the mode share."""
    if band not in BAND_POINTS:
        raise ValidationError(f"band must be one of {', '.join(BAND_NAMES)}")
    if mode not in MODE_BP:
        raise ValidationError(f"mode must be one of {', '.join(MODES)}")
    return BAND_POINTS[band] * MODE_BP[mode] // 10_000


def grid_ok(grid_square: str) -> bool:
    """Whether a Maidenhead locator is spelled in range."""
    return _GRID.fullmatch(grid_square) is not None


def entry_fee_cents(licence_class: str) -> int:
    """Exact contest entry fee for one licence class."""
    max_power_watts(licence_class)
    return ENTRY_FEE_CENTS[licence_class]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a withdrawn entry, exact cents."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_station(_store: Store, values: Record) -> None:
    require_computed(values, "max_power_watts", max_power_watts(str(values["licence_class"])))
    if not grid_ok(str(values["grid_square"])):
        raise ValidationError(f"grid_square {values['grid_square']} is not a locator")


def _check_antenna(store: Store, values: Record) -> None:
    band = str(values["band"])
    if band not in BANDS_KHZ:
        raise ValidationError(f"band must be one of {', '.join(BAND_NAMES)}")
    centre = sum(BANDS_KHZ[band]) // 2
    expected = (
        quarter_wave_mm(centre)
        if values["antenna_kind"] == "vertical"
        else dipole_length_mm(centre)
    )
    require_computed(values, "length_mm", expected)
    if creating(values):
        station = store.get("radio_stations", int(values["station_id"]))
        if station["status"] != "active":
            raise ConflictError(f"station {station['callsign']} is {station['status']}")


def _check_contact(store: Store, values: Record) -> None:
    band = band_for_frequency(int(values["frequency_khz"]))
    if values["band"] != band:
        raise ValidationError(f"{values['frequency_khz']} kHz is the {band} band")
    require_computed(values, "points", contact_points(band, str(values["mode"])))
    for field in ("rst_sent", "rst_received"):
        if not rst_ok(int(values[field]), str(values["mode"])):
            raise ValidationError(f"{field} {values[field]} is not a legal report")
    if not creating(values):
        return
    station = store.get("radio_stations", int(values["station_id"]))
    if station["status"] != "active":
        raise ConflictError(f"station {station['callsign']} is {station['status']}")
    if int(values["power_watts"]) > int(station["max_power_watts"]):
        raise ValidationError(
            f"{values['power_watts']} W exceeds the {station['licence_class']} ceiling"
        )
    if values["worked_callsign"] == station["callsign"]:
        raise ValidationError("a station cannot work itself")
    logged = parse_ts(str(values["logged_at"]), "logged_at")
    day_start = logged.replace(hour=0, minute=0, second=0, microsecond=0)
    duplicates = store.count_between(
        "radio_contacts",
        "logged_at",
        day_start,
        day_start + timedelta(days=1),
        {
            "station_id": int(values["station_id"]),
            "worked_callsign": values["worked_callsign"],
            "band": band,
            "mode": values["mode"],
            "status": ("logged", "qsl_sent", "confirmed"),
        },
    )
    if duplicates:
        raise ConflictError("that station is already worked on this band and mode today")


def _check_entry(store: Store, values: Record) -> None:
    station = store.get("radio_stations", int(values["station_id"]))
    require_computed(values, "fee_cents", entry_fee_cents(str(station["licence_class"])))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    if ends <= starts or ends - starts > timedelta(hours=72):
        raise ValidationError("a contest entry runs up to seventy-two hours")
    if creating(values) and station["status"] != "active":
        raise ConflictError(f"station {station['callsign']} is {station['status']}")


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


def readability_word(readability: int) -> str:
    """Spoken word for the readability digit of an RST report."""
    words = {
        1: "unreadable",
        2: "barely readable",
        3: "readable with difficulty",
        4: "readable",
        5: "perfectly readable",
    }
    try:
        return words[readability]
    except KeyError:
        raise ValidationError("readability runs one to five") from None


def power_share_bp(power_watts: int, licence_class: str) -> int:
    """Share of the licence ceiling a transmission uses, in bp."""
    ceiling = max_power_watts(licence_class)
    if power_watts < 1 or power_watts > ceiling:
        raise ValidationError("power sits outside the licence ceiling")
    return power_watts * 10_000 // ceiling


def quote_ham_radio(licence_class: str, frequency_khz: int, mode: str) -> Record:
    """Power ceiling, band, dipole length, and points for a plan."""
    band = band_for_frequency(frequency_khz)
    return {
        "licence_class": licence_class,
        "max_power_watts": max_power_watts(licence_class),
        "band": band,
        "dipole_length_mm": dipole_length_mm(frequency_khz),
        "contact_points": contact_points(band, mode),
        "entry_fee_cents": entry_fee_cents(licence_class),
    }


SPECS = specs_of(STATION_SPEC, ANTENNA_SPEC, CONTACT_SPEC, ENTRY_SPEC)
