"""Service layer for ham_radio_club: transactional domain logic.

Bands, licence ceilings, RST scales, antenna maths, points,
and specs live in ``ham_radio_club_domain``; this module
keeps stations, antennas, contacts, and contest entries,
with claimed points summed in SQL over the contest window
inside the settle transaction.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.ham_radio_club_domain import (
    BAND_NAMES,
    BANDS_KHZ,
    LICENCE_CLASSES,
    MODES,
    band_for_frequency,
    cancellation_refund_cents,
    contact_points,
    dipole_length_mm,
    entry_fee_cents,
    max_power_watts,
    quarter_wave_mm,
    swr_tenths,
    swr_verdict,
)
from rinkline.store import Record, Store


def add_station(
    store: Store, callsign: str, operator_name: str, licence_class: str, grid_square: str
) -> Record:
    """Register a station; its power ceiling follows the licence."""
    return store.add(
        "radio_stations",
        callsign=callsign,
        operator_name=operator_name,
        licence_class=licence_class,
        max_power_watts=max_power_watts(licence_class),
        grid_square=grid_square,
    )


def add_antenna(
    store: Store,
    station_id: int,
    antenna_kind: str,
    band: str,
    gain_dbi_tenths: int,
    height_m: int,
) -> Record:
    """Register an antenna cut for its band centre."""
    centre = sum(BANDS_KHZ[band]) // 2 if band in BANDS_KHZ else 0
    length = quarter_wave_mm(centre) if antenna_kind == "vertical" else dipole_length_mm(centre)
    with store.transaction():
        return store.add(
            "radio_antennas",
            station_id=station_id,
            antenna_kind=antenna_kind,
            band=band,
            length_mm=length,
            gain_dbi_tenths=gain_dbi_tenths,
            height_m=height_m,
        )


def measure_swr(store: Store, antenna_id: int, forward_watts: int, reflected_watts: int) -> Record:
    """Measure an antenna's SWR and sideline a poor match."""
    measured = swr_tenths(forward_watts, reflected_watts)
    with store.transaction():
        antenna = store.get("radio_antennas", antenna_id)
        if antenna["status"] == "retired":
            raise ConflictError("a retired antenna takes no measurements")
        row = store.update("radio_antennas", antenna_id, {"swr_tenths": measured})
        if swr_verdict(measured) == "poor" and row["status"] == "in_service":
            row = store.transition("radio_antennas", antenna_id, "out_of_service")
    row["swr_verdict"] = swr_verdict(measured)
    return row


def log_contact(
    store: Store,
    station_id: int,
    worked_callsign: str,
    mode: str,
    frequency_khz: int,
    power_watts: int,
    rst_sent: int,
    rst_received: int,
    logged_at: str,
) -> Record:
    """Log a contact; band and points derive from the frequency."""
    parse_ts(logged_at, "logged_at")
    band = band_for_frequency(frequency_khz)
    with store.transaction():
        row = store.add(
            "radio_contacts",
            station_id=station_id,
            worked_callsign=worked_callsign,
            band=band,
            mode=mode,
            frequency_khz=frequency_khz,
            power_watts=power_watts,
            rst_sent=rst_sent,
            rst_received=rst_received,
            points=contact_points(band, mode),
            logged_at=logged_at,
        )
        station = store.get("radio_stations", station_id)
    row["erp_watts"] = power_watts
    row["power_share_bp"] = power_watts * 10_000 // int(station["max_power_watts"])
    return row


def enter_contest(
    store: Store, station_id: int, contest_code: str, starts_at: str, ends_at: str
) -> Record:
    """Enter a contest; the fee follows the station's licence."""
    parse_ts(starts_at, "starts_at")
    parse_ts(ends_at, "ends_at")
    with store.transaction():
        station = store.get("radio_stations", station_id)
        return store.add(
            "radio_contest_entries",
            station_id=station_id,
            contest_code=contest_code,
            starts_at=starts_at,
            ends_at=ends_at,
            fee_cents=entry_fee_cents(str(station["licence_class"])),
        )


def settle_entry(store: Store, entry_id: int) -> Record:
    """Settle an entry on points logged inside its window."""
    with store.transaction():
        entry = store.get("radio_contest_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        starts = parse_ts(str(entry["starts_at"]))
        ends = parse_ts(str(entry["ends_at"]))
        points = store.sum_between(
            "radio_contacts",
            "points",
            "logged_at",
            starts,
            ends,
            {"station_id": int(entry["station_id"]), "status": ("logged", "qsl_sent", "confirmed")},
        )
        contacts = store.count_between(
            "radio_contacts",
            "logged_at",
            starts,
            ends,
            {"station_id": int(entry["station_id"]), "status": ("logged", "qsl_sent", "confirmed")},
        )
        row = store.transition(
            "radio_contest_entries", entry_id, "settled", {"claimed_points": points}
        )
    row["contacts_in_window"] = contacts
    return row


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Withdraw a contest entry for its notice-ladder refund."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("radio_contest_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} already {entry['status']}")
        refund = cancellation_refund_cents(
            int(entry["fee_cents"]), str(entry["starts_at"]), withdrawn_at
        )
        return store.transition(
            "radio_contest_entries", entry_id, "withdrawn", {"refund_cents": refund}
        )


def station_position(store: Store, station_id: int) -> Record:
    """One station's contacts, points, and antennas in SQL."""
    station = store.get("radio_stations", station_id)
    return {
        "station": station,
        "contacts": store.count(
            "radio_contacts",
            {"station_id": station_id, "status": ("logged", "qsl_sent", "confirmed")},
        ),
        "confirmed": store.count(
            "radio_contacts", {"station_id": station_id, "status": "confirmed"}
        ),
        "points": store.sum_field(
            "radio_contacts",
            "points",
            {"station_id": station_id, "status": ("logged", "qsl_sent", "confirmed")},
        ),
        "contacts_by_band": store.group_counts(
            "radio_contacts", "band", {"station_id": station_id}, choices=BAND_NAMES
        ),
        "antennas_in_service": store.count(
            "radio_antennas", {"station_id": station_id, "status": "in_service"}
        ),
    }


def worked_before(store: Store, station_id: int, worked_callsign: str) -> list[Record]:
    """Every logged contact with one callsign, newest band first."""
    store.get("radio_stations", station_id)
    return store.list(
        "radio_contacts",
        where={"station_id": station_id, "worked_callsign": worked_callsign},
        order="logged_at",
    )


def ham_radio_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Stations, contacts, points, and entries in a window."""
    window = store.window(start, end)
    return {
        "stations_by_licence": store.group_counts(
            "radio_stations", "licence_class", choices=LICENCE_CLASSES
        ),
        "contacts": window.count("radio_contacts", "logged_at"),
        "contacts_by_mode": store.group_counts("radio_contacts", "mode", choices=MODES),
        "points": window.total(
            "radio_contacts", "points", "logged_at", status=("logged", "qsl_sent", "confirmed")
        ),
        "entries": window.count("radio_contest_entries", "starts_at"),
        "fees_cents": store.sum_field(
            "radio_contest_entries", "fee_cents", {"status": ("entered", "settled")}
        ),
    }


def band_activity(store: Store, station_id: int) -> Record:
    """Contacts and points per band for one station, in SQL."""
    station = store.get("radio_stations", station_id)
    contacts = store.group_counts(
        "radio_contacts",
        "band",
        {"station_id": station_id, "status": ("logged", "qsl_sent", "confirmed")},
        choices=BAND_NAMES,
    )
    points = {
        band: store.sum_field(
            "radio_contacts",
            "points",
            {
                "station_id": station_id,
                "band": band,
                "status": ("logged", "qsl_sent", "confirmed"),
            },
        )
        for band in BAND_NAMES
    }
    return {
        "station": station,
        "contacts_by_band": contacts,
        "points_by_band": points,
        "bands_worked": len([band for band, n in contacts.items() if n > 0]),
    }
