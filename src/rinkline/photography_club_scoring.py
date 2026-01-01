"""Scoring for the photography club: exact arithmetic.

Crop factors, focal lengths, hyperfocal distance, weighted
scores, outing fees, and print costs, with the catalogue
constants they price from, split from
``photography_club_domain`` apart from validators and specs."""

from __future__ import annotations

from rinkline.errors import ValidationError

SENSORS = ("full_frame", "aps_c", "micro_four_thirds", "medium_format", "film_35mm")


CROP_TENTHS = {
    "full_frame": 10,
    "aps_c": 15,
    "micro_four_thirds": 20,
    "medium_format": 8,
    "film_35mm": 10,
}


MEMBER_TIERS = ("member", "student", "life")


# Outing fee share by tier, basis points of the headline fee:
# students pay half, life members ride free but still book a seat.
TIER_FEE_BP = {"member": 10_000, "student": 5_000, "life": 0}


PAPERS = ("matte", "gloss", "lustre", "fine_art")


PAPER_RATE_CENTS = {"matte": 12, "gloss": 15, "lustre": 18, "fine_art": 40}


JUDGE_WEIGHTS = (4, 3, 3)


def crop_tenths(sensor: str) -> int:
    """Crop factor in tenths for a sensor, refused if unknown."""
    if sensor not in CROP_TENTHS:
        raise ValidationError(f"sensor must be one of {', '.join(SENSORS)}: {sensor!r}")
    return CROP_TENTHS[sensor]


def effective_focal_mm(focal_mm: int, sensor: str) -> int:
    """Full-frame-equivalent focal length on a cropped sensor."""
    if focal_mm < 1:
        raise ValidationError("focal_mm must be positive")
    return focal_mm * crop_tenths(sensor) // 10


def hyperfocal_mm(focal_mm: int, aperture_tenths: int, sensor: str) -> int:
    """Hyperfocal distance in millimetres, circle scaled by crop.

    The club's field card uses a 0.03 mm circle of confusion at
    full frame, tightened by the crop factor; the arithmetic is
    carried in integers so the card and the register agree.
    """
    if focal_mm < 1 or aperture_tenths < 10:
        raise ValidationError("focal_mm positive and aperture at least f/1.0")
    circle_thousandths = 300 // crop_tenths(sensor)
    return focal_mm * focal_mm * 10_000 // (aperture_tenths * circle_thousandths) + focal_mm


def weighted_score_bp(composition: int, technical: int, impact: int) -> int:
    """Judged score from three marks out of ten, weighted 4-3-3."""
    for name, mark in (
        ("composition", composition),
        ("technical", technical),
        ("impact", impact),
    ):
        if not 0 <= mark <= 10:
            raise ValidationError(f"{name} must sit 0-10")
    comp_w, tech_w, impact_w = JUDGE_WEIGHTS
    total = composition * comp_w + technical * tech_w + impact * impact_w
    return total * 100


def outing_fee_cents(headline_cents: int, tier: str) -> int:
    """Fee a member tier pays toward an outing's headline cost."""
    if headline_cents < 0:
        raise ValidationError("headline_cents must not be negative")
    if tier not in TIER_FEE_BP:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return headline_cents * TIER_FEE_BP[tier] // 10_000


def print_cost_cents(width_mm: int, height_mm: int, paper: str) -> int:
    """Print cost from area at the paper's rate per square decimetre."""
    if width_mm < 1 or height_mm < 1:
        raise ValidationError("print width and height must be positive")
    if paper not in PAPER_RATE_CENTS:
        raise ValidationError(f"paper must be one of {', '.join(PAPERS)}: {paper!r}")
    square_decimetres = width_mm * height_mm // 10_000
    return max(1, square_decimetres) * PAPER_RATE_CENTS[paper]


def megapixels_needed(width_mm: int, height_mm: int, dpi: int) -> int:
    """Whole megapixels a print size needs at a stated resolution."""
    if width_mm < 1 or height_mm < 1 or dpi < 1:
        raise ValidationError("width, height, and dpi must be positive")
    # Millimetres to inches in tenths, pixels across and down.
    across = width_mm * dpi * 10 // 254
    down = height_mm * dpi * 10 // 254
    return (across * down + 999_999) // 1_000_000


def exposure_stops(aperture_tenths: int, iso: int) -> int:
    """Whole stops of light a setting gathers from f/16 at ISO 100.

    A field approximation stated once: each halving of the
    f-number from f/16 is two stops, each doubling of ISO one.
    The register uses it only to flag night outings that need
    tripods, never to set a camera.
    """
    if aperture_tenths < 10 or iso < 50:
        raise ValidationError("aperture at least f/1.0 and iso at least 50")
    stops = 0
    f_number = 160
    while f_number > aperture_tenths * 2:
        f_number //= 2
        stops += 2
    sensitivity = 100
    while sensitivity < iso:
        sensitivity *= 2
        stops += 1
    return stops
