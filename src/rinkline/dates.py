"""Date/time handling: everything stored is UTC ISO-8601 with a Z suffix.

Operators may type offsets (``2026-12-26T18:00+02:00``); we normalise to
UTC on the way in so overlap and ordering comparisons are plain string
comparisons in SQLite. Naive datetimes are rejected rather than guessed.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from rinkline.errors import ValidationError

_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    return datetime.now(UTC)


def format_ts(moment: datetime) -> str:
    """Render an aware datetime as canonical UTC ``...Z`` text."""
    if moment.tzinfo is None:
        raise ValidationError("timestamp must carry a timezone")
    return moment.astimezone(UTC).strftime(_FORMAT)


def now_text() -> str:
    return format_ts(utcnow())


def parse_ts(raw: str, field: str = "timestamp") -> datetime:
    """Parse ISO-8601 input; a bare date means midnight UTC that day."""
    text = raw.strip()
    if not text:
        raise ValidationError(f"{field} must not be empty")
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        raise ValidationError(f"{field} is not ISO-8601: {raw!r}") from None
    if parsed.tzinfo is None:
        if "T" not in text and " " not in text:
            parsed = parsed.replace(tzinfo=UTC)
        else:
            raise ValidationError(f"{field} needs a timezone offset or Z: {raw!r}")
    return parsed.astimezone(UTC)


def normalise_ts(raw: str, field: str = "timestamp") -> str:
    return format_ts(parse_ts(raw, field))


def minutes_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 60.0


def add_minutes(moment: datetime, minutes: float) -> datetime:
    return moment + timedelta(minutes=minutes)


def require_order(start: datetime, end: datetime, what: str) -> None:
    if end <= start:
        raise ValidationError(f"{what} must end after it starts")


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """Half-open overlap: back-to-back intervals do not clash."""
    return a_start < b_end and b_start < a_end


def record_window(record: Mapping[str, object]) -> tuple[datetime, datetime]:
    """Parsed (starts_at, ends_at) window of a stored record."""
    return parse_ts(str(record["starts_at"])), parse_ts(str(record["ends_at"]))
