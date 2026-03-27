"""Ham radio domain: bands, ceilings, RST, SWR, points."""

from __future__ import annotations

import pytest

from rinkline import ham_radio_club as radio
from rinkline.errors import ValidationError


def test_band_for_frequency_edges() -> None:
    assert radio.band_for_frequency(1_800) == "160m"
    assert radio.band_for_frequency(7_100) == "40m"
    assert radio.band_for_frequency(14_350) == "20m"
    assert radio.band_for_frequency(145_500) == "2m"
    assert radio.band_for_frequency(433_000) == "70cm"
    with pytest.raises(ValidationError, match="outside every"):
        radio.band_for_frequency(9_000)


def test_licence_power_ceilings() -> None:
    assert radio.max_power_watts("foundation") == 25
    assert radio.max_power_watts("intermediate") == 100
    assert radio.max_power_watts("full") == 400
    assert radio.entry_fee_cents("full") == 1_200
    with pytest.raises(ValidationError, match="licence_class"):
        radio.max_power_watts("pirate")


def test_wavelength_and_antenna_lengths() -> None:
    assert radio.wavelength_mm(14_000) == 21_428
    assert radio.dipole_length_mm(14_000) == 10_714
    assert radio.quarter_wave_mm(14_000) == 5_357
    assert radio.dipole_length_mm(145_000) == 1_034
    with pytest.raises(ValidationError, match="positive"):
        radio.wavelength_mm(0)


def test_rst_scales_by_mode() -> None:
    assert radio.rst_ok(599, "cw")
    assert radio.rst_ok(579, "ssb")
    assert radio.rst_ok(334, "digital")
    assert not radio.rst_ok(578, "ssb")
    assert not radio.rst_ok(699, "cw")
    assert not radio.rst_ok(590, "cw")
    assert not radio.rst_ok(509, "cw")
    with pytest.raises(ValidationError, match="mode"):
        radio.rst_ok(599, "spark")


def test_swr_tenths_and_verdict() -> None:
    assert radio.swr_tenths(100, 0) == 10
    assert radio.swr_tenths(100, 4) == 15
    assert radio.swr_tenths(100, 25) == 30
    assert radio.swr_verdict(15) == "good"
    assert radio.swr_verdict(25) == "usable"
    assert radio.swr_verdict(26) == "poor"
    with pytest.raises(ValidationError, match="below forward"):
        radio.swr_tenths(100, 100)


def test_erp_gain_doubles_per_three_db() -> None:
    assert radio.erp_watts(100, 0) == 100
    assert radio.erp_watts(100, 30) == 200
    assert radio.erp_watts(100, 60) == 400
    assert radio.erp_watts(100, -30) == 50
    with pytest.raises(ValidationError, match="outside"):
        radio.erp_watts(0, 0)


def test_contact_points_band_at_mode_share() -> None:
    assert radio.contact_points("20m", "ssb") == 1
    assert radio.contact_points("160m", "cw") == 4
    assert radio.contact_points("70cm", "fm") == 3
    assert radio.contact_points("6m", "digital") == 5
    with pytest.raises(ValidationError, match="band"):
        radio.contact_points("11m", "ssb")


def test_grid_locator_spelling() -> None:
    assert radio.grid_ok("IO91")
    assert radio.grid_ok("IO91wm")
    assert not radio.grid_ok("ZZ99")
    assert not radio.grid_ok("IO9")
    assert not radio.grid_ok("io91")


def test_quote_and_refund_ladder() -> None:
    quote = radio.quote_ham_radio("intermediate", 14_200, "cw")
    assert quote["band"] == "20m"
    assert quote["max_power_watts"] == 100
    assert quote["entry_fee_cents"] == 800
    starts = "2027-06-01T00:00:00Z"
    assert radio.cancellation_refund_cents(800, starts, "2027-05-01T00:00:00Z") == 720
    assert radio.cancellation_refund_cents(800, starts, "2027-05-28T00:00:00Z") == 400
    assert radio.cancellation_refund_cents(800, starts, "2027-05-31T00:00:00Z") == 200


@pytest.mark.parametrize(
    ("frequency", "band"),
    [(3_600, "80m"), (21_200, "15m"), (28_500, "10m"), (50_100, "6m")],
)
def test_band_table(frequency: int, band: str) -> None:
    assert radio.band_for_frequency(frequency) == band


def test_readability_words() -> None:
    assert radio.readability_word(1) == "unreadable"
    assert radio.readability_word(3) == "readable with difficulty"
    assert radio.readability_word(5) == "perfectly readable"
    with pytest.raises(ValidationError, match="one to five"):
        radio.readability_word(6)


def test_power_share_basis_points() -> None:
    assert radio.power_share_bp(25, "foundation") == 10_000
    assert radio.power_share_bp(50, "intermediate") == 5_000
    assert radio.power_share_bp(100, "full") == 2_500
    with pytest.raises(ValidationError, match="outside"):
        radio.power_share_bp(100, "foundation")


@pytest.mark.parametrize(
    ("band", "mode", "points"),
    [("80m", "ssb", 2), ("40m", "fm", 0), ("15m", "cw", 3), ("2m", "digital", 5)],
)
def test_points_table(band: str, mode: str, points: int) -> None:
    assert radio.contact_points(band, mode) == points


@pytest.mark.parametrize(
    ("frequency", "dipole"),
    [(7_100, 21_126), (21_200, 7_075), (28_500, 5_263), (50_100, 2_994)],
)
def test_dipole_table(frequency: int, dipole: int) -> None:
    assert radio.dipole_length_mm(frequency) == dipole


@pytest.mark.parametrize(
    ("licence", "ceiling", "fee"),
    [("foundation", 25, 500), ("intermediate", 100, 800), ("full", 400, 1_200)],
)
def test_licence_table(licence: str, ceiling: int, fee: int) -> None:
    assert radio.max_power_watts(licence) == ceiling
    assert radio.entry_fee_cents(licence) == fee


@pytest.mark.parametrize(
    ("forward", "reflected", "swr"),
    [(100, 0, 10), (100, 1, 12), (100, 9, 18), (50, 2, 15)],
)
def test_swr_table(forward: int, reflected: int, swr: int) -> None:
    assert radio.swr_tenths(forward, reflected) == swr


@pytest.mark.parametrize(
    ("power", "licence", "share"),
    [(10, "foundation", 4_000), (25, "intermediate", 2_500), (200, "full", 5_000)],
)
def test_share_table(power: int, licence: str, share: int) -> None:
    assert radio.power_share_bp(power, licence) == share


@pytest.mark.parametrize(("readability", "word"), [(2, "barely readable"), (4, "readable")])
def test_readability_table(readability: int, word: str) -> None:
    assert radio.readability_word(readability) == word
