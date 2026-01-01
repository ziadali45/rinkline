"""Scoring for the printmaking studio: exact arithmetic.

Plate life, impression prices, ink and paper quantities,
sheet fit, and booking fees, with the catalogue constants
they price from, split from ``printmaking_studio_domain``
apart from validators and specs."""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError
from rinkline.units import basis_points

TECHNIQUES = ("etching", "aquatint", "drypoint", "linocut", "woodcut", "screenprint")


TIERS = ("member", "student", "resident")


# Impressions a plate survives by technique before the image
# softens past selling: drypoint burr wears fastest of all.
PLATE_LIFE = {
    "etching": 200,
    "aquatint": 120,
    "drypoint": 30,
    "linocut": 500,
    "woodcut": 400,
    "screenprint": 1_000,
}


# Press hire per hour in cents by tier.
HOURLY_CENTS = {"member": 700, "student": 350, "resident": 250}


# A print needs a handling margin of paper beyond the plate.
PAPER_MARGIN_MM = 50


# Ink film at full coverage, grams per square metre of plate.
INK_GRAMS_PER_M2 = 12


def plate_life(technique: str) -> int:
    """Impressions a plate of this technique survives."""
    if technique not in PLATE_LIFE:
        raise ValidationError(f"technique must be one of {', '.join(TECHNIQUES)}: {technique!r}")
    return PLATE_LIFE[technique]


def impression_price_cents(base_cents: int, number: int, edition_size: int) -> int:
    """Price of impression ``number`` as the edition thins out.

    The first half sells at base; each later tenth of the
    edition adds five percent of base, so the last impressions
    carry the scarcity the early buyers took a chance on.
    """
    if base_cents < 1 or edition_size < 1 or not 1 <= number <= edition_size:
        raise ValidationError("base, size, and number must sit inside the edition")
    share_bp = basis_points(number, edition_size, "edition size")
    steps = max(0, (share_bp - 5_000) // 1_000)
    return base_cents + base_cents * steps * 5 // 100


def ink_grams(width_mm: int, height_mm: int, coverage_bp: int) -> int:
    """Ink one impression lays down, whole grams, rounded up."""
    if width_mm < 1 or height_mm < 1 or not 0 <= coverage_bp <= 10_000:
        raise ValidationError("plate dimensions positive, coverage 0-10000 bp")
    area_m2_x10000 = width_mm * height_mm // 100
    grams_x10000 = area_m2_x10000 * INK_GRAMS_PER_M2 * coverage_bp // 10_000
    return max(1, (grams_x10000 + 9_999) // 10_000) if coverage_bp else 0


def paper_sheets_needed(impressions: int) -> int:
    """Sheets to set aside, a tenth extra for spoilage, rounded up."""
    if impressions < 1:
        raise ValidationError("impressions must be positive")
    return (impressions * 11 + 9) // 10


def sheet_fits_plate(
    sheet_width_mm: int, sheet_height_mm: int, plate_width_mm: int, plate_height_mm: int
) -> bool:
    """Whether a sheet leaves the handling margin round a plate."""
    margin = 2 * PAPER_MARGIN_MM
    return sheet_width_mm >= plate_width_mm + margin and sheet_height_mm >= plate_height_mm + margin


def booking_fee_cents(minutes: int, tier: str) -> int:
    """Press hire for a booking length at the tier hourly rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if tier not in HOURLY_CENTS:
        raise ValidationError(f"tier must be one of {', '.join(TIERS)}: {tier!r}")
    return HOURLY_CENTS[tier] * minutes // 60


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a press booking runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "press booking")
    return int((ends - starts).total_seconds()) // 60
