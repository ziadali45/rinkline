"""Notice-based refunds: the one home for the tier arithmetic.

Group bookings, catering orders, and party bookings each refund by
how much notice a cancellation gives, but the tiers differ per slice
(groups need longer notice than parties). The slices pass their own
thresholds; the arithmetic — full at or beyond the full-notice line,
half rounded down at or beyond the half line, nothing inside it —
exists exactly once, here, in exact integer cents.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ValidationError


def notice_refund_cents(
    paid_cents: int,
    event_at: str,
    cancelled_at: str,
    *,
    full_notice_days: int,
    half_notice_days: int,
) -> int:
    """Refund of ``paid_cents`` for cancelling at an explicit date.

    Both dates are operator-supplied timestamps; nothing here reads
    the clock, so a refund quote is reproducible from the record.
    """
    if paid_cents < 0:
        raise ValidationError(f"paid_cents must be >= 0: {paid_cents}")
    if not 0 <= half_notice_days < full_notice_days:
        raise ValidationError(
            f"refund tiers must satisfy 0 <= half < full days: "
            f"{half_notice_days}, {full_notice_days}"
        )
    notice = parse_ts(event_at) - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=full_notice_days):
        return paid_cents
    if notice >= timedelta(days=half_notice_days):
        return paid_cents // 2
    return 0
