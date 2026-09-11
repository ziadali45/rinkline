"""Ham radio services: stations, antennas, contacts, contests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface
from rinkline import ham_radio_club as radio
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
LOGGED = "2027-01-10T12:00:00Z"


def make_station(store: Store, licence: str = "full", callsign: str = "M0ABC") -> int:
    station = radio.add_station(store, callsign, "Sam Operator", licence, "IO91wm")
    return int(station["id"])


def test_station_ceiling_and_grid(store: Store) -> None:
    station = radio.add_station(store, "M7XYZ", "Jo", "foundation", "IO91")
    assert station["max_power_watts"] == 25
    with pytest.raises(ValidationError, match="not a locator"):
        radio.add_station(store, "M0BAD", "Kit", "full", "ZZ99")


def test_antenna_cut_for_band_centre(store: Store) -> None:
    station_id = make_station(store)
    dipole = radio.add_antenna(store, station_id, "dipole", "20m", 21, 10)
    assert dipole["length_mm"] == radio.dipole_length_mm(14_175)
    vertical = radio.add_antenna(store, station_id, "vertical", "40m", 0, 8)
    assert vertical["length_mm"] == radio.quarter_wave_mm(7_150)


def test_poor_swr_sidelines_antenna(store: Store) -> None:
    station_id = make_station(store)
    antenna = radio.add_antenna(store, station_id, "yagi", "2m", 90, 12)
    good = radio.measure_swr(store, int(antenna["id"]), 100, 4)
    assert good["swr_tenths"] == 15
    assert good["swr_verdict"] == "good"
    assert good["status"] == "in_service"
    poor = radio.measure_swr(store, int(antenna["id"]), 100, 25)
    assert poor["swr_verdict"] == "poor"
    assert poor["status"] == "out_of_service"


def test_contact_band_points_and_power_ceiling(store: Store) -> None:
    station_id = make_station(store, "foundation", "M7ABC")
    contact = radio.log_contact(store, station_id, "G4XYZ", "ssb", 14_200, 25, 579, 569, LOGGED)
    assert contact["band"] == "20m"
    assert contact["points"] == 1
    assert contact["power_share_bp"] == 10_000
    with pytest.raises(ValidationError, match="exceeds the foundation ceiling"):
        radio.log_contact(store, station_id, "G4ZZZ", "ssb", 14_210, 100, 579, 569, LOGGED)
    with pytest.raises(ValidationError, match="not a legal report"):
        radio.log_contact(store, station_id, "G4ZZZ", "ssb", 14_210, 10, 578, 569, LOGGED)


def test_duplicate_contact_same_day_band_mode(store: Store) -> None:
    station_id = make_station(store)
    radio.log_contact(store, station_id, "G4XYZ", "cw", 7_020, 100, 599, 589, LOGGED)
    with pytest.raises(ConflictError, match="already worked"):
        radio.log_contact(
            store, station_id, "G4XYZ", "cw", 7_030, 100, 599, 589, "2027-01-10T18:00:00Z"
        )
    other_mode = radio.log_contact(
        store, station_id, "G4XYZ", "ssb", 7_100, 100, 579, 569, "2027-01-10T19:00:00Z"
    )
    assert other_mode["band"] == "40m"
    next_day = radio.log_contact(
        store, station_id, "G4XYZ", "cw", 7_020, 100, 599, 589, "2027-01-11T12:00:00Z"
    )
    assert next_day["points"] == 1
    worked = radio.worked_before(store, station_id, "G4XYZ")
    assert len(worked) == 3


def test_self_contact_refused(store: Store) -> None:
    station_id = make_station(store)
    with pytest.raises(ValidationError, match="work itself"):
        radio.log_contact(store, station_id, "M0ABC", "cw", 7_020, 100, 599, 599, LOGGED)


def test_contest_settle_sums_window_points(store: Store) -> None:
    station_id = make_station(store)
    entry = radio.enter_contest(
        store, station_id, "JAN-CW", "2027-01-10T00:00:00Z", "2027-01-11T00:00:00Z"
    )
    assert entry["fee_cents"] == 1_200
    radio.log_contact(store, station_id, "G4XYZ", "cw", 1_850, 100, 599, 589, LOGGED)
    radio.log_contact(store, station_id, "G4ZZZ", "cw", 7_020, 100, 599, 589, LOGGED)
    radio.log_contact(
        store, station_id, "G4AAA", "cw", 7_020, 100, 599, 589, "2027-01-12T12:00:00Z"
    )
    settled = radio.settle_entry(store, int(entry["id"]))
    assert settled["claimed_points"] == 5
    assert settled["contacts_in_window"] == 2
    with pytest.raises(ConflictError, match="is settled"):
        radio.settle_entry(store, int(entry["id"]))


def test_withdraw_entry_refund(store: Store) -> None:
    station_id = make_station(store, "intermediate", "2E0ABC")
    entry = radio.enter_contest(
        store, station_id, "FEB-SSB", "2027-02-10T00:00:00Z", "2027-02-11T00:00:00Z"
    )
    withdrawn = radio.withdraw_entry(store, int(entry["id"]), "2027-01-10T00:00:00Z")
    assert withdrawn["refund_cents"] == 720


def test_station_position_and_summary(store: Store) -> None:
    station_id = make_station(store)
    radio.add_antenna(store, station_id, "dipole", "20m", 21, 10)
    contact = radio.log_contact(store, station_id, "G4XYZ", "cw", 14_020, 100, 599, 589, LOGGED)
    store.transition("radio_contacts", int(contact["id"]), "qsl_sent")
    store.transition("radio_contacts", int(contact["id"]), "confirmed")
    position = radio.station_position(store, station_id)
    assert position["contacts"] == 1
    assert position["confirmed"] == 1
    assert position["contacts_by_band"]["20m"] == 1
    summary = radio.ham_radio_summary(store, JAN, FEB)
    assert summary["contacts"] == 1
    assert summary["contacts_by_mode"]["cw"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "hamradio quote")
    require_permission(ctx_factory("operator").actor, "hamradio contact")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "hamradio stations")
    require_permission(ctx_factory("manager").actor, "hamradio summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "ham radio club",
        [
            manager(
                radio.station_add,
                {
                    "callsign": "M0CLI",
                    "operator_name": "Sam",
                    "licence_class": "full",
                    "grid_square": "IO91wm",
                },
                save="station",
            ),
            operator(
                radio.antenna_add,
                {
                    "station_id": ref("station"),
                    "antenna_kind": "dipole",
                    "band": "20m",
                    "gain_dbi_tenths": "21",
                    "height_m": "10",
                },
                save="antenna",
            ),
            operator(
                radio.swr,
                {"id": ref("antenna"), "forward_watts": "100", "reflected_watts": "4"},
                save="measured",
                checks=(("swr_verdict", "good"),),
            ),
            operator(
                radio.contact,
                {
                    "station_id": ref("station"),
                    "worked_callsign": "G4XYZ",
                    "mode": "cw",
                    "frequency_khz": "14020",
                    "power_watts": "100",
                    "rst_sent": "599",
                    "rst_received": "589",
                    "logged_at": LOGGED,
                },
                save="contact",
                checks=(("band", "20m"),),
            ),
            operator(radio.qsl_send, {"id": ref("contact")}, checks=(("status", "qsl_sent"),)),
            manager(
                radio.quote,
                {"licence_class": "full", "frequency_khz": "14200", "mode": "ssb"},
                save="quote",
                checks=(("max_power_watts", 400),),
            ),
            manager(
                radio.list_stations,
                {"licence_class": "full"},
                save="stations",
                checks=(("list:callsign", ["M0CLI"]),),
            ),
            manager(
                radio.summary,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("contacts", 1),),
            ),
        ],
    )


def test_band_activity_groups_points(store: Store) -> None:
    station_id = make_station(store)
    radio.log_contact(store, station_id, "G4XYZ", "cw", 1_850, 100, 599, 589, LOGGED)
    radio.log_contact(store, station_id, "G4ZZZ", "ssb", 14_200, 100, 579, 569, LOGGED)
    radio.log_contact(store, station_id, "G4AAA", "ssb", 14_250, 100, 579, 569, LOGGED)
    activity = radio.band_activity(store, station_id)
    assert activity["contacts_by_band"]["160m"] == 1
    assert activity["contacts_by_band"]["20m"] == 2
    assert activity["points_by_band"]["160m"] == 4
    assert activity["points_by_band"]["20m"] == 2
    assert activity["bands_worked"] == 2


def test_suspended_station_refuses_contact(store: Store) -> None:
    station_id = make_station(store)
    store.transition("radio_stations", station_id, "suspended")
    with pytest.raises(ConflictError, match="is suspended"):
        radio.log_contact(store, station_id, "G4XYZ", "cw", 7_020, 100, 599, 589, LOGGED)
    store.transition("radio_stations", station_id, "active")
    contact = radio.log_contact(store, station_id, "G4XYZ", "cw", 7_020, 100, 599, 589, LOGGED)
    assert contact["status"] == "logged"


def test_voided_contact_frees_duplicate(store: Store) -> None:
    station_id = make_station(store)
    contact = radio.log_contact(store, station_id, "G4XYZ", "cw", 7_020, 100, 599, 589, LOGGED)
    store.transition("radio_contacts", int(contact["id"]), "void")
    relogged = radio.log_contact(
        store, station_id, "G4XYZ", "cw", 7_025, 100, 599, 589, "2027-01-10T13:00:00Z"
    )
    assert relogged["status"] == "logged"
    position = radio.station_position(store, station_id)
    assert position["contacts"] == 1


def test_cli_station_lifecycle_and_band_activity(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    station = radio.station_add(
        manager,
        {
            "callsign": "M0LIF",
            "operator_name": "Jo",
            "licence_class": "intermediate",
            "grid_square": "IO92ab",
        },
    )
    station_id = str(station["id"])
    assert radio.station_suspend(manager, {"id": station_id})["status"] == "suspended"
    assert radio.station_reinstate(manager, {"id": station_id})["status"] == "active"
    radio.contact(
        operator,
        {
            "station_id": station_id,
            "worked_callsign": "G4XYZ",
            "mode": "cw",
            "frequency_khz": "7025",
            "power_watts": "50",
            "rst_sent": "599",
            "rst_received": "589",
            "logged_at": LOGGED,
        },
    )
    activity = radio.bands(manager, {"id": station_id})
    assert activity["bands_worked"] == 1
    assert radio.station_retire(manager, {"id": station_id})["status"] == "retired"


def test_antenna_retire_refuses_measurement(store: Store) -> None:
    station_id = make_station(store)
    antenna = radio.add_antenna(store, station_id, "dipole", "40m", 0, 9)
    store.transition("radio_antennas", int(antenna["id"]), "retired")
    with pytest.raises(ConflictError, match="retired antenna"):
        radio.measure_swr(store, int(antenna["id"]), 100, 4)


def test_contest_too_long_refused(store: Store) -> None:
    station_id = make_station(store)
    with pytest.raises(ValidationError, match="seventy-two"):
        radio.enter_contest(
            store, station_id, "LONG", "2027-01-10T00:00:00Z", "2027-01-14T00:00:00Z"
        )
