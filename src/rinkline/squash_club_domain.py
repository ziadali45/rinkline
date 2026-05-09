"""Domain layer for squash_club.

Constants and rules: point-a-rally games to eleven, tin heights
by court kind, racket legality, let/stroke appeal outcomes,
rating movement, fees, validators, and specs. The transactional
half lives in ``squash_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

COURT_KINDS = ("singles", "doubles")
# The tin is the board across the front wall: a ball striking it
# is out. Singles tins stand 480 mm, doubles tins 330 mm, and a
# court registered with the wrong tin is not the court it claims.
TIN_HEIGHT_MM = {"singles": 480, "doubles": 330}
COURT_WIDTH_MM = {"singles": 6_400, "doubles": 7_620}
GRADES = ("premier", "a_grade", "b_grade", "c_grade", "social")
MEMBER_KINDS = ("member", "guest", "junior")
MATCH_STATUSES = ("scheduled", "playing", "finished", "cancelled")
APPEAL_KINDS = ("let", "stroke", "no_let")
# What an appeal does to the rally score: a stroke awards the
# rally to the appellant, a let replays it, a no-let lets the
# rally result stand against the appellant.
APPEAL_POINT = {"stroke": 1, "let": 0, "no_let": -1}
BEST_OF = (3, 5)
GAME_POINTS = 11
# A racket head may span at most 500 sq cm and the frame at most
# 686 mm long; string tension is recorded in whole pounds.
MAX_HEAD_AREA_SQ_CM = 500
MAX_RACKET_LENGTH_MM = 686
# Court fee per scheduled game before the member share, in cents;
# a doubles court carries the wider hall and costs more a game.
GAME_FEE_CENTS = {"singles": 220, "doubles": 300}
MEMBER_BP = {"member": 10_000, "guest": 14_000, "junior": 6_000}
REFUND_TIERS = ((72, 9_000), (24, 5_000), (4, 2_500))
# Rating points by the loser's rating advantage band, widest last.
RATING_BANDS = ((49, 6), (149, 9), (249, 12), (399, 15), (10_000, 18))


def game_winner(points_one: int, points_two: int) -> int:
    """1 or 2 for a finished game, 0 while it still runs.

    Point-a-rally scoring: eleven points, but at ten-all the game
    runs until one player leads by two, however long that takes.
    """
    if min(points_one, points_two) < 0:
        raise ValidationError("rally points cannot be negative")
    lead = points_one - points_two
    if max(points_one, points_two) >= GAME_POINTS and abs(lead) >= 2:
        return 1 if lead > 0 else 2
    return 0


def valid_final_score(points_one: int, points_two: int) -> bool:
    """Whether a score could be the moment a game ended.

    11-9 and 13-11 are endings; 12-9 is not, because the game
    would already have closed at 11-9, and 11-10 still runs.
    """
    winner = game_winner(points_one, points_two)
    if winner == 0:
        return False
    loser_points = points_two if winner == 1 else points_one
    winner_points = points_one if winner == 1 else points_two
    # Past eleven the loser must have stood at ten-all or beyond
    # and finished exactly two behind.
    if winner_points > GAME_POINTS:
        return loser_points == winner_points - 2 >= GAME_POINTS - 1
    return loser_points <= GAME_POINTS - 2


def games_to_win(best_of: int) -> int:
    """Games a player needs to close a best-of match."""
    if best_of not in BEST_OF:
        raise ValidationError("best_of must be 3 or 5")
    return best_of // 2 + 1


def serve_box(points_won_by_server: int, first_box: str) -> str:
    """Which service box the server uses after winning a rally.

    The server alternates boxes while they keep winning rallies;
    the box they started the hand in decides the parity.
    """
    if first_box not in ("left", "right"):
        raise ValidationError("first_box is left or right")
    if points_won_by_server < 0:
        raise ValidationError("points won cannot be negative")
    if points_won_by_server % 2 == 0:
        return first_box
    return "right" if first_box == "left" else "left"


def appeal_point(kind: str) -> int:
    """Rally points an appeal outcome gives the appellant."""
    if kind not in APPEAL_POINT:
        raise ValidationError(f"appeal kind must be one of {', '.join(APPEAL_KINDS)}")
    return APPEAL_POINT[kind]


def rating_delta(winner_rating: int, loser_rating: int) -> int:
    """Points the winner takes, by how far above them the loser stood."""
    gap = loser_rating - winner_rating
    return next(points for ceiling, points in RATING_BANDS if gap <= ceiling)


def match_fee_cents(court_kind: str, best_of: int, member_kind: str) -> int:
    """Exact match fee: scheduled games at the member share."""
    if court_kind not in GAME_FEE_CENTS:
        raise ValidationError(f"court_kind must be one of {', '.join(COURT_KINDS)}")
    games_to_win(best_of)  # refuses a best-of squash does not play
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return GAME_FEE_CENTS[court_kind] * best_of * MEMBER_BP[member_kind] // 10_000


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund for a cancelled squash match, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_court(_store: Store, values: Record) -> None:
    kind = str(values["court_kind"])
    if int(values["tin_height_mm"]) != TIN_HEIGHT_MM[kind]:
        raise ValidationError(f"a {kind} tin stands {TIN_HEIGHT_MM[kind]} mm high")
    if int(values["width_mm"]) != COURT_WIDTH_MM[kind]:
        raise ValidationError(f"a {kind} court is {COURT_WIDTH_MM[kind]} mm wide")


def _check_racket(_store: Store, values: Record) -> None:
    if int(values["head_area_sq_cm"]) > MAX_HEAD_AREA_SQ_CM:
        raise ValidationError("racket head passes the 500 sq cm ceiling")
    if int(values["length_mm"]) > MAX_RACKET_LENGTH_MM:
        raise ValidationError("racket frame passes the 686 mm ceiling")


def _check_match(store: Store, values: Record) -> None:
    if int(values["player_one_id"]) == int(values["player_two_id"]):
        raise ValidationError("a match needs two different players")
    court = store.get("squash_courts", int(values["court_id"]))
    fee = match_fee_cents(
        str(court["court_kind"]), int(values["best_of"]), str(values["member_kind"])
    )
    require_computed(values, "fee_cents", fee)
    if creating(values):
        store.get_in("squash_courts", int(court["id"]), ("in_service",), "court")
        for key in ("player_one_id", "player_two_id"):
            player = store.get("squash_players", int(values[key]))
            if player["status"] != "active":
                raise ConflictError(f"player {player['code']} is {player['status']}")


def _check_game(store: Store, values: Record) -> None:
    score = (int(values["points_one"]), int(values["points_two"]))
    if not valid_final_score(*score):
        raise ValidationError(f"{score[0]}-{score[1]} is not a finished game score")
    match = store.get("squash_matches", int(values["match_id"]))
    expected = int(match["player_one_id"]) if score[0] > score[1] else int(match["player_two_id"])
    require_computed(values, "winner_id", expected)
    if creating(values):
        store.get_in("squash_matches", int(match["id"]), ("playing",), "match")
        played = store.count("squash_games", {"match_id": int(match["id"]), "status": "recorded"})
        if int(values["game_number"]) != played + 1:
            raise ValidationError(f"next game is number {played + 1}")


def _check_appeal(store: Store, values: Record) -> None:
    require_computed(values, "point_delta", appeal_point(str(values["kind"])))
    match = store.get("squash_matches", int(values["match_id"]))
    appellant = int(values["appellant_id"])
    if appellant not in (int(match["player_one_id"]), int(match["player_two_id"])):
        raise ValidationError("the appellant is not playing this match")
    if creating(values) and match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")


COURT_SPEC = spec(
    "squash_courts",
    code=text(max_length=20),
    name=text(max_length=80),
    court_kind=text(choices=COURT_KINDS),
    tin_height_mm=count(minimum=100, maximum=1_000),
    width_mm=count(minimum=1_000, maximum=20_000),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_court,
)
PLAYER_SPEC = spec(
    "squash_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    grade=text(choices=GRADES),
    rating=count(minimum=0, maximum=3_000),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
RACKET_SPEC = spec(
    "squash_rackets",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    head_area_sq_cm=count(minimum=1, maximum=1_000),
    length_mm=count(minimum=1, maximum=1_000),
    string_tension_lb=count(minimum=10, maximum=40),
    status=status("in_bag", ("in_bag", "lost", "retired")),
    unique=("code",),
    transitions={"in_bag": ("lost", "retired"), "lost": ("in_bag", "retired")},
    validate=_check_racket,
)
MATCH_SPEC = spec(
    "squash_matches",
    court_id=ref(),
    player_one_id=ref(),
    player_two_id=ref(),
    best_of=count(minimum=3, maximum=5),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    starts_at=stamp(),
    refund_cents=money(default=0),
    games_one=count(minimum=0, maximum=3, default=0),
    winner_id=count(minimum=0, maximum=10_000_000, default=0),
    games_two=count(minimum=0, maximum=3, default=0),
    status=status("scheduled", MATCH_STATUSES),
    transitions={"playing": ("finished", "cancelled"), "scheduled": ("playing", "cancelled")},
    validate=_check_match,
)
GAME_SPEC = spec(
    "squash_games",
    match_id=ref(),
    game_number=count(minimum=1, maximum=5),
    played_at=stamp(),
    points_one=count(minimum=0, maximum=99),
    points_two=count(minimum=0, maximum=99),
    minutes_played=count(minimum=0, maximum=180),
    winner_id=count(minimum=1, maximum=10_000_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_game,
)
APPEAL_SPEC = spec(
    "squash_appeals",
    match_id=ref(),
    appellant_id=ref(),
    kind=text(choices=APPEAL_KINDS),
    point_delta=count(minimum=-1, maximum=1),
    decided_at=stamp(),
    rally_score_one=count(minimum=0, maximum=99),
    rally_score_two=count(minimum=0, maximum=99),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_appeal,
)


def quote_squash(court_kind: str, best_of: int, member_kind: str, points_won: int) -> Record:
    """Exact fee, games needed, and the next service box."""
    return {
        "court_kind": court_kind,
        "fee_cents": match_fee_cents(court_kind, best_of, member_kind),
        "games_to_win": games_to_win(best_of),
        "tin_height_mm": TIN_HEIGHT_MM.get(court_kind, 0),
        "serve_box": serve_box(points_won, "right"),
    }


SPECS = specs_of(COURT_SPEC, PLAYER_SPEC, RACKET_SPEC, MATCH_SPEC, GAME_SPEC, APPEAL_SPEC)
