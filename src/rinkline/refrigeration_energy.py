"""Refrigeration energy maths: alert bands, tariffs, exposure, forecast.

Pure functions over reading rows, split from the command/spec module so
the plant arithmetic can be read and tested without the CLI surface.
Thresholds and tariff rules are documented in ``refrigeration``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from itertools import pairwise

from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record

BRINE_WARN_C = -8.0
BRINE_CRITICAL_C = -5.0
ICE_WARN_C = -2.0
ICE_CRITICAL_C = 0.0
LOAD_WARN_PCT = 90.0
LOAD_CRITICAL_PCT = 98.0
RATE_WARN_KW = 250.0
PEAK_START_HOUR = 7
PEAK_END_HOUR = 22
OFFPEAK_FRACTION = 0.5
MAX_FORECAST_DAYS = 90


def classify(
    brine_temp_c: float, ice_temp_c: float, load_pct: float, rate_kw: float | None
) -> tuple[str, list[str]]:
    """Alert state and reasons for one reading; critical beats warning."""
    reasons: list[str] = []
    level = "ok"
    checks = (
        (
            brine_temp_c > BRINE_CRITICAL_C,
            "critical",
            f"brine {brine_temp_c:g} C above {BRINE_CRITICAL_C:g} C",
        ),
        (
            brine_temp_c > BRINE_WARN_C,
            "warning",
            f"brine {brine_temp_c:g} C above {BRINE_WARN_C:g} C",
        ),
        (ice_temp_c > ICE_CRITICAL_C, "critical", f"ice {ice_temp_c:g} C is melting"),
        (ice_temp_c > ICE_WARN_C, "warning", f"ice {ice_temp_c:g} C above {ICE_WARN_C:g} C"),
        (load_pct > LOAD_CRITICAL_PCT, "critical", f"load {load_pct:g}% near maximum"),
        (load_pct > LOAD_WARN_PCT, "warning", f"load {load_pct:g}% above {LOAD_WARN_PCT:g}%"),
        (
            rate_kw is not None and rate_kw > RATE_WARN_KW,
            "warning",
            f"energy rate {rate_kw:g} kW above {RATE_WARN_KW:g} kW" if rate_kw else "",
        ),
    )
    for tripped, severity, reason in checks:
        if not tripped:
            continue
        reasons.append(reason)
        if severity == "critical":
            level = "critical"
        elif level == "ok":
            level = "warning"
    return level, reasons


def energy_rate_kw(previous: Record, current: Record) -> float:
    hours = (
        minutes_between(
            parse_ts(str(previous["recorded_at"])), parse_ts(str(current["recorded_at"]))
        )
        / 60.0
    )
    if hours <= 0:
        raise ValidationError("readings must be in time order")
    return (float(current["meter_kwh"]) - float(previous["meter_kwh"])) / hours


def intervals(rows: list[Record]) -> Iterator[tuple[Record, Record, float, float]]:
    """Consecutive (previous, current, hours, kwh) spans, in order."""
    ordered = sorted(rows, key=lambda row: str(row["recorded_at"]))
    for previous, current in pairwise(ordered):
        hours = (
            minutes_between(
                parse_ts(str(previous["recorded_at"])), parse_ts(str(current["recorded_at"]))
            )
            / 60.0
        )
        yield previous, current, hours, float(current["meter_kwh"]) - float(previous["meter_kwh"])


def is_peak(moment: datetime) -> bool:
    return PEAK_START_HOUR <= moment.hour < PEAK_END_HOUR


def tariff_split(rows: list[Record], cents_per_kwh: int) -> Record:
    """Peak/off-peak kWh and cost; interval priced by its start hour."""
    if cents_per_kwh < 1:
        raise ValidationError("cents_per_kwh must be at least 1")
    peak_kwh = 0.0
    offpeak_kwh = 0.0
    for previous, _current, _hours, kwh in intervals(rows):
        if is_peak(parse_ts(str(previous["recorded_at"]))):
            peak_kwh += kwh
        else:
            offpeak_kwh += kwh
    cost = peak_kwh * cents_per_kwh + offpeak_kwh * cents_per_kwh * OFFPEAK_FRACTION
    return {
        "peak_kwh": round(peak_kwh, 3),
        "offpeak_kwh": round(offpeak_kwh, 3),
        "total_kwh": round(peak_kwh + offpeak_kwh, 3),
        "cents_per_kwh": cents_per_kwh,
        "cost_cents": round(cost),
    }


def daily_summary(rows: list[Record]) -> list[Record]:
    """Per-UTC-day energy, worst brine, and alert count."""
    days: dict[str, Record] = {}
    for row in sorted(rows, key=lambda r: str(r["recorded_at"])):
        day = str(row["recorded_at"])[:10]
        bucket = days.setdefault(
            day,
            {
                "date": day,
                "readings": 0,
                "energy_kwh": 0.0,
                "max_brine_temp_c": float(row["brine_temp_c"]),
                "alert_readings": 0,
            },
        )
        bucket["readings"] += 1
        bucket["max_brine_temp_c"] = max(
            float(bucket["max_brine_temp_c"]), float(row["brine_temp_c"])
        )
        if row["status"] != "ok":
            bucket["alert_readings"] += 1
    for _previous, current, _hours, kwh in intervals(rows):
        day = str(current["recorded_at"])[:10]
        if day in days:
            days[day]["energy_kwh"] = round(float(days[day]["energy_kwh"]) + kwh, 3)
    return [days[day] for day in sorted(days)]


def exposure(rows: list[Record]) -> Record:
    """Degree-hours above warning lines, trapezoid over each interval."""
    brine_degree_hours = 0.0
    ice_degree_hours = 0.0
    alert_hours = 0.0
    for previous, current, hours, _kwh in intervals(rows):
        brine_excess = (
            max(0.0, float(previous["brine_temp_c"]) - BRINE_WARN_C)
            + max(0.0, float(current["brine_temp_c"]) - BRINE_WARN_C)
        ) / 2
        ice_excess = (
            max(0.0, float(previous["ice_temp_c"]) - ICE_WARN_C)
            + max(0.0, float(current["ice_temp_c"]) - ICE_WARN_C)
        ) / 2
        brine_degree_hours += brine_excess * hours
        ice_degree_hours += ice_excess * hours
        if previous["status"] != "ok":
            alert_hours += hours
    return {
        "readings": len(rows),
        "brine_degree_hours": round(brine_degree_hours, 3),
        "ice_degree_hours": round(ice_degree_hours, 3),
        "alert_hours": round(alert_hours, 3),
    }


def forecast(rows: list[Record], days: int, cents_per_kwh: int) -> Record:
    """Linear kWh/day extrapolation from first to last reading."""
    if not 1 <= days <= MAX_FORECAST_DAYS:
        raise ValidationError(f"days must be 1-{MAX_FORECAST_DAYS}: {days}")
    if len(rows) < 2:
        raise ValidationError("need at least two readings to forecast")
    ordered = sorted(rows, key=lambda row: str(row["recorded_at"]))
    span_hours = (
        minutes_between(
            parse_ts(str(ordered[0]["recorded_at"])), parse_ts(str(ordered[-1]["recorded_at"]))
        )
        / 60.0
    )
    if span_hours < 1:
        raise ValidationError("readings span under an hour; forecast would be noise")
    used = float(ordered[-1]["meter_kwh"]) - float(ordered[0]["meter_kwh"])
    per_day = used / (span_hours / 24.0)
    projected = per_day * days
    return {
        "days": days,
        "observed_kwh_per_day": round(per_day, 3),
        "projected_kwh": round(projected, 3),
        "projected_meter_kwh": round(float(ordered[-1]["meter_kwh"]) + projected, 3),
        "projected_cost_cents": round(projected * cents_per_kwh),
        "basis_readings": len(ordered),
    }
