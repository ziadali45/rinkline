"""Exact unit conversions from Decimal inputs, stated once.

Slices weigh, measure, and rate in whole grams, millilitres,
watts, tenths of a degree, and becquerels. Callers who hold a
Decimal in the larger unit convert here, and a fraction of the
whole unit is refused rather than rounded: a harvest, a dose,
or a fridge reading must not quietly gain or lose a gram, a
millilitre, or a tenth on the way into the register. Slices
re-export the conversion their domain speaks in.
"""

from __future__ import annotations

from decimal import Decimal

from rinkline.errors import ValidationError

__all__ = (
    "bq_from_decimal",
    "grams_from_kg",
    "ml_from_litres",
    "tenths_from_celsius",
    "watts_from_kw",
)


def _whole(value: Decimal, factor: int, unit: str) -> int:
    scaled = value * factor
    if scaled != scaled.to_integral_value():
        raise ValidationError(f"{value} is not a whole number of {unit}")
    return int(scaled)


def grams_from_kg(kilograms: Decimal) -> int:
    """Whole grams from a Decimal kilogram weight, fractions refused."""
    grams = _whole(kilograms, 1_000, "grams")
    if grams <= 0:
        raise ValidationError("weight must be positive")
    return grams


def ml_from_litres(litres: Decimal) -> int:
    """Whole millilitres from a Decimal litre volume, fractions refused."""
    millilitres = _whole(litres, 1_000, "millilitres")
    if millilitres <= 0:
        raise ValidationError("volume must be positive")
    return millilitres


def watts_from_kw(kilowatts: Decimal) -> int:
    """Whole watts from a Decimal kilowatt rating, fractions refused."""
    watts = _whole(kilowatts, 1_000, "watts")
    if watts <= 0:
        raise ValidationError("rating must be positive")
    return watts


def tenths_from_celsius(celsius: Decimal) -> int:
    """Whole tenths of a degree, finer fractions refused."""
    return _whole(celsius, 10, "tenths of a degree")


def bq_from_decimal(value: Decimal) -> int:
    """Whole becquerels per cubic metre, fractions refused."""
    becquerels = _whole(value, 1, "becquerels")
    if becquerels < 0:
        raise ValidationError("becquerels must not be negative")
    return becquerels
