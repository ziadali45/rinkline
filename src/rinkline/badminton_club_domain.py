"""Domain layer for badminton_club.

Constants and rules: rally scoring to twenty-one with the
two-point margin and thirty cap, shuttle speed ratings from
hall temperature, string tension bands by player grade,
court fees by peak band, ladder points, validators, and
specs. The transactional half lives in
``badminton_club_services``.
"""

from __future__ import annotations

from rinkline.badminton_club_scoring import COURT_SURFACES as COURT_SURFACES
from rinkline.badminton_club_scoring import GAME_CAP as GAME_CAP
from rinkline.badminton_club_scoring import GAME_TARGET as GAME_TARGET
from rinkline.badminton_club_scoring import GAMES_TO_WIN as GAMES_TO_WIN
from rinkline.badminton_club_scoring import HALF_HOUR_CENTS as HALF_HOUR_CENTS
from rinkline.badminton_club_scoring import MATCH_FORMATS as MATCH_FORMATS
from rinkline.badminton_club_scoring import PEAK_START_HOUR as PEAK_START_HOUR
from rinkline.badminton_club_scoring import PLAYER_GRADES as PLAYER_GRADES
from rinkline.badminton_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.badminton_club_scoring import SHUTTLE_GRAMS as SHUTTLE_GRAMS
from rinkline.badminton_club_scoring import SPEED_BANDS as SPEED_BANDS
from rinkline.badminton_club_scoring import TENSION_LBS as TENSION_LBS
from rinkline.badminton_club_scoring import _check_court_booking as _check_court_booking
from rinkline.badminton_club_scoring import _check_game as _check_game
from rinkline.badminton_club_scoring import _check_match as _check_match
from rinkline.badminton_club_scoring import _check_racket as _check_racket
from rinkline.badminton_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.badminton_club_scoring import court_fee_cents as court_fee_cents
from rinkline.badminton_club_scoring import game_score_legal as game_score_legal
from rinkline.badminton_club_scoring import game_winner as game_winner
from rinkline.badminton_club_scoring import grip_size as grip_size
from rinkline.badminton_club_scoring import ladder_points as ladder_points
from rinkline.badminton_club_scoring import peak_band as peak_band
from rinkline.badminton_club_scoring import quote_badminton as quote_badminton
from rinkline.badminton_club_scoring import rally_seconds_estimate as rally_seconds_estimate
from rinkline.badminton_club_scoring import restring_due_hours as restring_due_hours
from rinkline.badminton_club_scoring import shuttle_speed as shuttle_speed
from rinkline.badminton_club_scoring import shuttle_tube_cents as shuttle_tube_cents
from rinkline.badminton_club_scoring import shuttles_grams as shuttles_grams
from rinkline.badminton_club_scoring import tension_ok as tension_ok
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, specs_of

COURT_SPEC = spec(
    "badminton_courts",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=COURT_SURFACES),
    net_height_mm=count(minimum=1_400, maximum=1_700),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
BOOKING_SPEC = spec(
    "badminton_bookings",
    court_id=ref(),
    booked_by=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    status=status("booked", ("booked", "checked_in", "cancelled", "no_show")),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_court_booking,
)
MATCH_SPEC = spec(
    "badminton_matches",
    booking_id=ref(),
    match_format=text(choices=MATCH_FORMATS),
    home_name=text(max_length=80),
    away_name=text(max_length=80),
    shuttles_used=count(minimum=0, maximum=60, default=0),
    winner=text(max_length=10, required=False, default=""),
    status=status("playing", ("playing", "completed", "walkover")),
    transitions={"playing": ("completed", "walkover")},
    validate=_check_match,
)
GAME_SPEC = spec(
    "badminton_games",
    match_id=ref(),
    game_number=count(minimum=1, maximum=3),
    home_points=count(minimum=0, maximum=GAME_CAP),
    away_points=count(minimum=0, maximum=GAME_CAP),
    winner=text(choices=("home", "away")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_game,
)
RACKET_SPEC = spec(
    "badminton_rackets",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    grade=text(choices=PLAYER_GRADES),
    tension_lbs=count(minimum=10, maximum=40),
    strung_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_racket,
)


SPECS = specs_of(COURT_SPEC, BOOKING_SPEC, MATCH_SPEC, GAME_SPEC, RACKET_SPEC)
