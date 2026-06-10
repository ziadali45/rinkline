"""Domain layer for pickleball_club.

Constants and rules: side-out scoring, the two-server rotation
in doubles, game targets with a two-point margin and a cap,
ratings in hundredths, fees, validators, and specs. Only the
serving side scores; losing a rally as first server hands the
serve to the partner, and losing it as second server is the
side out. The transactional half lives in
``pickleball_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

SIDES = ("us", "them")
GAME_TARGETS = (11, 15, 21)
WIN_MARGIN = 2
# The cap stops a deuce game running all evening: at target
# plus four, the next point takes it whatever the margin.
CAP_EXTRA = 4
GAMES_TO_WIN_MATCH = 2
FORMATS = ("singles", "doubles")
SURFACES = ("acrylic", "wood", "asphalt")
MEMBER_KINDS = ("member", "guest", "junior")
PICKLEBALL_FEE_CENTS = {"member": 600, "guest": 950, "junior": 350}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))


def other_side(side: str) -> str:
    """The side across the net from a stated side."""
    if side not in SIDES:
        raise ValidationError(f"side must be one of {', '.join(SIDES)}")
    return "them" if side == "us" else "us"


def game_cap(target: int) -> int:
    """Highest score a game to the target can reach."""
    if target not in GAME_TARGETS:
        raise ValidationError(f"target must be one of {GAME_TARGETS}")
    return target + CAP_EXTRA


def game_winner(points: int, opponent_points: int, target: int) -> str | None:
    """Winning side of a finished game, or None while it runs.

    A side wins at the target with two clear, or at the cap by
    any margin; a score past the cap, or a target reached with
    the margin already larger than the rally that crossed it,
    is a card the rallies cannot have produced.
    """
    cap = game_cap(target)
    if min(points, opponent_points) < 0 or max(points, opponent_points) > cap:
        raise ValidationError(f"game scores sit between 0 and the {cap} cap")
    high, low = max(points, opponent_points), min(points, opponent_points)
    if high < target or (high - low < WIN_MARGIN and high < cap):
        return None
    if high > target and high - low > WIN_MARGIN and high < cap:
        raise ValidationError("the game would already have ended a rally earlier")
    return "us" if points > opponent_points else "them"


def validate_final_score(points: int, opponent_points: int, target: int) -> str:
    """Refuse a recorded game score that is not a finished game."""
    winner = game_winner(points, opponent_points, target)
    if winner is None:
        raise ValidationError(f"{points}-{opponent_points} is not a finished game to {target}")
    return winner


def next_serve(
    serving_side: str, server_number: int, rally_winner: str, match_format: str
) -> tuple[str, int]:
    """Who serves next after a rally, under side-out scoring.

    Winning on serve keeps the same server serving. Losing as
    first server in doubles passes the serve to the partner;
    losing as second server, or at all in singles, is the
    side out and the other side starts again at first server.
    """
    other_side(serving_side)
    other_side(rally_winner)
    if match_format not in FORMATS:
        raise ValidationError(f"format must be one of {', '.join(FORMATS)}")
    if server_number not in (1, 2):
        raise ValidationError("server_number must be 1 or 2")
    if match_format == "singles" and server_number != 1:
        raise ValidationError("singles has no second server")
    if rally_winner == serving_side:
        return serving_side, server_number
    if match_format == "doubles" and server_number == 1:
        return serving_side, 2
    return other_side(serving_side), 1


def score_call(points: int, opponent_points: int, server_number: int) -> str:
    """The three-number call a doubles server makes before serving."""
    if min(points, opponent_points) < 0 or server_number not in (1, 2):
        raise ValidationError("a score call needs scores and a server number")
    return f"{points}-{opponent_points}-{server_number}"


def rating_band(rating_hundredths: int) -> str:
    """Skill band for a rating stated in hundredths, 350 is 3.50."""
    if not 200 <= rating_hundredths <= 800:
        raise ValidationError("rating_hundredths must sit between 200 and 800")
    if rating_hundredths < 300:
        return "novice"
    if rating_hundredths < 400:
        return "intermediate"
    if rating_hundredths < 500:
        return "advanced"
    return "open"


def match_fee_cents(member_kind: str) -> int:
    """Court fee for a match, by member kind."""
    if member_kind not in PICKLEBALL_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return PICKLEBALL_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund for a cancelled court booking, by notice."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    game_cap(int(values["target_points"]))
    if int(values["player_id"]) == int(values["opponent_id"]):
        raise ValidationError("both sides of the net need different players")
    if not creating(values):
        return
    court = store.get("pkl_courts", int(values["court_id"]))
    if court["status"] != "in_service":
        raise ConflictError(f"court {court['code']} is {court['status']}")
    for key in ("player_id", "opponent_id"):
        player = store.get("pkl_players", int(values[key]))
        if player["status"] != "active":
            raise ConflictError(f"player {player['code']} is {player['status']}")


def _check_game(store: Store, values: Record) -> None:
    validate_final_score(
        int(values["points"]), int(values["opponent_points"]), int(values["target_points"])
    )
    if not creating(values):
        return
    match = store.get("pkl_matches", int(values["match_id"]))
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    if int(values["target_points"]) != int(match["target_points"]):
        raise ValidationError("games are played to the match target")
    taken = store.count("pkl_games", {"match_id": int(values["match_id"]), "status": "recorded"})
    if int(values["game_number"]) != taken + 1:
        raise ValidationError(f"next game is number {taken + 1}")


def _check_rally(store: Store, values: Record) -> None:
    if not creating(values) and values.get("status") == "void":
        return  # voiding a rally rewrites no score
    match = store.get("pkl_matches", int(values["match_id"]))
    # Points and the next serve are recomputed from the rallies
    # already in the book for this match, in rally order; the
    # stored row must match that recomputation exactly.
    prior = store.list(
        "pkl_rallies",
        where={"match_id": int(values["match_id"]), "status": "recorded"},
        order="rally_number",
    )
    if creating(values):
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        if int(values["rally_number"]) != len(prior) + 1:
            raise ValidationError(f"next rally is number {len(prior) + 1}")
        history = prior
    else:
        history = [row for row in prior if int(row["id"]) != int(values["id"])]
    serving, server = "us", 1
    points = {"us": 0, "them": 0}
    for row in history:
        if row["serving_side"] != serving or int(row["server_number"]) != server:
            raise ValidationError("the rally book breaks the serve rotation")
        if row["rally_winner"] == serving:
            points[serving] += 1
        serving, server = next_serve(
            serving, server, str(row["rally_winner"]), str(match["format"])
        )
    if game_winner(points["us"], points["them"], int(match["target_points"])) is not None:
        raise ValidationError("the game is already decided; no further rallies")
    if values["serving_side"] != serving or int(values["server_number"]) != server:
        raise ValidationError(f"next serve is {serving} server {server}")
    if values["rally_winner"] == serving:
        points[serving] += 1
    require_computed(values, "points", points["us"])
    require_computed(values, "opponent_points", points["them"])


COURT_SPEC = spec(
    "pkl_courts",
    code=text(max_length=24),
    name=text(max_length=80),
    surface=text(choices=SURFACES),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
PLAYER_SPEC = spec(
    "pkl_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    rating_hundredths=count(minimum=200, maximum=800),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
PADDLE_SPEC = spec(
    "pkl_paddles",
    code=text(max_length=20),
    weight_grams=count(minimum=180, maximum=320),
    grip_tenths_mm=count(minimum=100, maximum=140),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
MATCH_SPEC = spec(
    "pkl_matches",
    court_id=ref(),
    player_id=ref(),
    opponent_id=ref(),
    starts_at=stamp(),
    format=text(choices=FORMATS),
    target_points=count(minimum=11, maximum=21),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    games_won=count(minimum=0, maximum=3, default=0),
    opponent_games=count(minimum=0, maximum=3, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
GAME_SPEC = spec(
    "pkl_games",
    match_id=ref(),
    game_number=count(minimum=1, maximum=3),
    points=count(minimum=0, maximum=25),
    opponent_points=count(minimum=0, maximum=25),
    target_points=count(minimum=11, maximum=21),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    validate=_check_game,
    transitions={"recorded": ("void",)},
)
RALLY_SPEC = spec(
    "pkl_rallies",
    match_id=ref(),
    rally_number=count(minimum=1, maximum=500),
    serving_side=text(choices=SIDES),
    server_number=count(minimum=1, maximum=2),
    rally_winner=text(choices=SIDES),
    points=count(minimum=0, maximum=25, default=0),
    opponent_points=count(minimum=0, maximum=25, default=0),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_rally,
)


def quote_pickleball(target_points: int, member_kind: str, rating_hundredths: int) -> Record:
    """Game cap, match fee, and rating band for a booking."""
    return {
        "target_points": target_points,
        "cap_points": game_cap(target_points),
        "fee_cents": match_fee_cents(member_kind),
        "rating_band": rating_band(rating_hundredths),
        "games_to_win_match": GAMES_TO_WIN_MATCH,
    }


SPECS = specs_of(COURT_SPEC, PLAYER_SPEC, PADDLE_SPEC, MATCH_SPEC, GAME_SPEC, RALLY_SPEC)
