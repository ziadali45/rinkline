"""Domain layer for rowing_club.

Constants and rules: boat classes and their seats, minimum
hull weights and the ballast a light hull must carry, span
bands for sweep and sculling rigs, river verdicts from flow
and wind, exact outing fees, erg splits, validators, and
specs. The transactional half lives in
``rowing_club_services``.
"""

from __future__ import annotations

from rinkline.rowing_club_scoring import BOAT_CLASSES as BOAT_CLASSES
from rinkline.rowing_club_scoring import COX_MIN_GRAMS as COX_MIN_GRAMS
from rinkline.rowing_club_scoring import COXED_CLASSES as COXED_CLASSES
from rinkline.rowing_club_scoring import CREW_KINDS as CREW_KINDS
from rinkline.rowing_club_scoring import FLOW_CLOSED_CM_S as FLOW_CLOSED_CM_S
from rinkline.rowing_club_scoring import FLOW_RESTRICTED_CM_S as FLOW_RESTRICTED_CM_S
from rinkline.rowing_club_scoring import HALF_HOUR_CENTS as HALF_HOUR_CENTS
from rinkline.rowing_club_scoring import HANDICAP_PER_KM as HANDICAP_PER_KM
from rinkline.rowing_club_scoring import MEMBER_BP as MEMBER_BP
from rinkline.rowing_club_scoring import MEMBER_KINDS as MEMBER_KINDS
from rinkline.rowing_club_scoring import MIN_HULL_GRAMS as MIN_HULL_GRAMS
from rinkline.rowing_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.rowing_club_scoring import SCULLING_CLASSES as SCULLING_CLASSES
from rinkline.rowing_club_scoring import SEATS as SEATS
from rinkline.rowing_club_scoring import SPAN_MM as SPAN_MM
from rinkline.rowing_club_scoring import WIND_CLOSED_KMH as WIND_CLOSED_KMH
from rinkline.rowing_club_scoring import WIND_RESTRICTED_KMH as WIND_RESTRICTED_KMH
from rinkline.rowing_club_scoring import _check_boat as _check_boat
from rinkline.rowing_club_scoring import _check_erg as _check_erg
from rinkline.rowing_club_scoring import _check_outing as _check_outing
from rinkline.rowing_club_scoring import _check_seat as _check_seat
from rinkline.rowing_club_scoring import ballast_grams as ballast_grams
from rinkline.rowing_club_scoring import boat_speed_m_per_minute as boat_speed_m_per_minute
from rinkline.rowing_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.rowing_club_scoring import crew_average_grams as crew_average_grams
from rinkline.rowing_club_scoring import drag_factor as drag_factor
from rinkline.rowing_club_scoring import erg_split_seconds as erg_split_seconds
from rinkline.rowing_club_scoring import handicap_seconds as handicap_seconds
from rinkline.rowing_club_scoring import outing_fee_cents as outing_fee_cents
from rinkline.rowing_club_scoring import quote_rowing as quote_rowing
from rinkline.rowing_club_scoring import river_verdict as river_verdict
from rinkline.rowing_club_scoring import seats_for as seats_for
from rinkline.rowing_club_scoring import span_ok as span_ok
from rinkline.rowing_club_scoring import split_believable as split_believable
from rinkline.rowing_club_scoring import stroke_rate_band as stroke_rate_band
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, recorded_spec, specs_of

BOAT_SPEC = spec(
    "rowing_boats",
    code=text(max_length=20),
    name=text(max_length=80),
    boat_class=text(choices=BOAT_CLASSES),
    seats=count(minimum=1, maximum=8),
    weight_grams=count(minimum=1_000, maximum=300_000),
    ballast_grams=count(minimum=0, maximum=100_000),
    span_mm=count(minimum=1_000, maximum=2_500),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_boat,
)
OUTING_SPEC = spec(
    "rowing_outings",
    boat_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    crew_kind=text(choices=CREW_KINDS),
    member_kind=text(choices=MEMBER_KINDS),
    flow_cm_s=count(minimum=0, maximum=1_000),
    wind_kmh=count(minimum=0, maximum=200),
    fee_cents=money(),
    refund_cents=money(default=0),
    status=status("planned", ("planned", "launched", "completed", "cancelled")),
    transitions={"planned": ("launched", "cancelled"), "launched": ("completed",)},
    validate=_check_outing,
)
CREW_SPEC = spec(
    "rowing_crew",
    outing_id=ref(),
    seat_number=count(minimum=0, maximum=8),
    rower_name=text(max_length=80),
    role=text(choices=("rower", "cox")),
    weight_grams=count(minimum=30_000, maximum=200_000),
    status=status("assigned", ("assigned", "withdrawn")),
    transitions={"assigned": ("withdrawn",)},
    validate=_check_seat,
)
ERG_SPEC = recorded_spec(
    "rowing_erg_tests",
    rower_name=text(max_length=80),
    distance_m=count(minimum=100, maximum=50_000),
    seconds=count(minimum=1, maximum=20_000),
    split_seconds=count(minimum=1, maximum=1_000),
    tested_at=stamp(),
    validate=_check_erg,
)


SPECS = specs_of(BOAT_SPEC, OUTING_SPEC, CREW_SPEC, ERG_SPEC)
