"""Domain layer for the chess club: ratings, boards, validators, specs.

Split from ``chess_club_services`` so the declarative half (what
the tables are and which writes refuse) reads separately from the
transactional service functions; ``chess_club`` wires the CLI.
Ratings are whole points, scores are basis points of a point
(10000 win, 5000 draw, 0 loss), and money is integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points

PLAYER_STATUSES = ("active", "suspended", "retired")
NIGHT_STATUSES = ("scheduled", "open", "closed", "cancelled")
RESULTS = ("white_win", "draw", "black_win")
RESULT_SCORE_BP = {"white_win": 10_000, "draw": 5_000, "black_win": 0}
OPENINGS = (
    "sicilian",
    "french",
    "caro_kann",
    "queens_gambit",
    "kings_indian",
    "english",
    "london",
    "italian",
    "ruy_lopez",
    "scandinavian",
)
PUZZLE_THEMES = ("mate", "fork", "pin", "skewer", "endgame", "sacrifice", "deflection")
PUZZLE_STATUSES = ("available", "retired")
MIN_RATING = 100
MAX_RATING = 3_000
MAX_NIGHT_MINUTES = 360
# Expected score in basis points by rating advantage, widest band
# first: the club's published Elo table, stated once so a recorded
# game and the quote command can never disagree about a delta.
EXPECTED_BP = (
    (400, 9_200),
    (300, 8_500),
    (200, 7_600),
    (100, 6_400),
    (50, 5_700),
    (1, 5_100),
    (0, 5_000),
)


def expected_score_bp(rating: int, opponent_rating: int) -> int:
    """Expected score against an opponent, exact basis points."""
    for name, value in (("rating", rating), ("opponent_rating", opponent_rating)):
        if not MIN_RATING <= value <= MAX_RATING:
            raise ValidationError(f"{name} must sit {MIN_RATING}-{MAX_RATING}")
    diff = rating - opponent_rating
    if diff >= 0:
        return next(bp for edge, bp in EXPECTED_BP if diff >= edge)
    return 10_000 - next(bp for edge, bp in EXPECTED_BP if -diff >= edge)


def k_factor(rating: int, games_played: int) -> int:
    """Rating movement: new players move fast, masters barely."""
    if games_played < 0:
        raise ValidationError("games_played must not be negative")
    if games_played < 30:
        return 40
    if rating >= 2_400:
        return 10
    return 20


def elo_delta(rating: int, opponent_rating: int, score_bp: int, games_played: int) -> int:
    """Whole rating points gained or lost for one result."""
    if score_bp not in (0, 5_000, 10_000):
        raise ValidationError("score_bp must be 0, 5000, or 10000")
    expected = expected_score_bp(rating, opponent_rating)
    return k_factor(rating, games_played) * (score_bp - expected) // 10_000


def rating_band(rating: int) -> str:
    """Club band a rating sits in, from novice to master."""
    if not MIN_RATING <= rating <= MAX_RATING:
        raise ValidationError(f"rating must sit {MIN_RATING}-{MAX_RATING}")
    for edge, band in (
        (2_200, "master"),
        (2_000, "expert"),
        (1_800, "class_a"),
        (1_600, "class_b"),
        (1_400, "class_c"),
        (1_200, "class_d"),
    ):
        if rating >= edge:
            return band
    return "novice"


def night_capacity(boards: int) -> int:
    """Players a club night seats: two chairs at every board."""
    if boards < 1:
        raise ValidationError("boards must be positive")
    return boards * 2


def time_control_class(base_minutes: int, increment_seconds: int) -> str:
    """FIDE-style class from the estimated whole-game minutes."""
    if base_minutes < 1 or increment_seconds < 0:
        raise ValidationError("base_minutes positive, increment not negative")
    estimated = base_minutes + increment_seconds * 60 // 60
    if estimated < 10:
        return "blitz"
    if estimated < 60:
        return "rapid"
    return "classical"


def puzzle_delta(player_puzzle_rating: int, puzzle_rating: int, solved: bool) -> int:
    """Puzzle rating move: harder puzzles pay more, misses cost."""
    expected = expected_score_bp(player_puzzle_rating, puzzle_rating)
    score_bp = 10_000 if solved else 0
    return 24 * (score_bp - expected) // 10_000


def _check_night(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "club night")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_NIGHT_MINUTES:
        raise ValidationError(f"a club night runs at most {MAX_NIGHT_MINUTES} minutes")


def _check_game(store: Store, values: Record) -> None:
    if int(values["white_id"]) == int(values["black_id"]):
        raise ValidationError("a player cannot play both colours")
    expected = RESULT_SCORE_BP[str(values["result"])]
    require_computed(values, "white_score_bp", expected)
    if not creating(values):
        return
    night = store.get("chess_nights", int(values["night_id"]))
    if night["status"] not in ("scheduled", "open"):
        raise ConflictError(f"club night is {night['status']}")
    if int(values["board"]) > int(night["boards"]):
        raise ValidationError(f"board must sit 1-{night['boards']}")
    for colour in ("white_id", "black_id"):
        player = store.get("chess_players", int(values[colour]))
        if player["status"] != "active":
            raise ConflictError(f"player {player['name']!r} is {player['status']}")
    busy = store.list(
        "chess_games",
        where={"night_id": night["id"], "board": values["board"], "status": "recorded"},
    )
    if busy:
        raise ConflictError(f"board {values['board']} already has a recorded game")


def _check_attempt(store: Store, values: Record) -> None:
    puzzle = store.get("chess_puzzles", int(values["puzzle_id"]))
    if creating(values) and puzzle["status"] != "available":
        raise ConflictError(f"puzzle is {puzzle['status']}")
    if int(values["solved"]) and int(values["seconds"]) < 1:
        raise ValidationError("a solved puzzle states its seconds")


def _check_payment(store: Store, values: Record) -> None:
    night = store.get("chess_nights", int(values["night_id"]))
    if int(values["amount_cents"]) != int(night["fee_cents"]):
        raise ValidationError(f"amount_cents must be the night fee {night['fee_cents']}")
    if not creating(values):
        return
    paid = store.count(
        "chess_payments",
        {"player_id": values["player_id"], "night_id": values["night_id"], "status": "recorded"},
    )
    if paid:
        raise ConflictError("player has already paid for this club night")


PLAYER_SPEC = spec(
    "chess_players",
    name=text(),
    email=email("email"),
    rating=count(minimum=MIN_RATING, maximum=MAX_RATING),
    puzzle_rating=count(minimum=MIN_RATING, maximum=MAX_RATING, default=1_200),
    games_played=count(minimum=0, maximum=100_000, default=0),
    member_until=stamp(),
    status=status("active", PLAYER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)

NIGHT_SPEC = spec(
    "chess_nights",
    title=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    boards=count(minimum=1, maximum=60),
    fee_cents=money(),
    status=status("scheduled", NIGHT_STATUSES),
    transitions={"scheduled": ("open", "cancelled"), "open": ("closed", "cancelled")},
    validate=_check_night,
)

GAME_SPEC = recorded_spec(
    "chess_games",
    night_id=ref(),
    white_id=ref(),
    black_id=ref(),
    board=count(minimum=1, maximum=60),
    opening=text(choices=OPENINGS),
    result=text(choices=RESULTS),
    white_score_bp=count(minimum=0, maximum=10_000),
    moves=count(minimum=1, maximum=300),
    played_at=stamp(),
    validate=_check_game,
)

PUZZLE_SPEC = spec(
    "chess_puzzles",
    code=text(max_length=20),
    theme=text(choices=PUZZLE_THEMES),
    rating=count(minimum=MIN_RATING, maximum=MAX_RATING),
    solution_moves=count(minimum=1, maximum=20),
    status=status("available", PUZZLE_STATUSES),
    unique=("code",),
    transitions={"available": ("retired",), "retired": ("available",)},
)

ATTEMPT_SPEC = recorded_spec(
    "chess_puzzle_attempts",
    puzzle_id=ref(),
    player_id=ref(),
    attempted_at=stamp(),
    solved=flag(),
    seconds=count(minimum=0, maximum=3_600, default=0),
    validate=_check_attempt,
)

PAYMENT_SPEC = recorded_spec(
    "chess_payments",
    player_id=ref(),
    night_id=ref(),
    amount_cents=money(),
    paid_at=stamp(),
    validate=_check_payment,
)

SPECS = specs_of(PLAYER_SPEC, NIGHT_SPEC, GAME_SPEC, PUZZLE_SPEC, ATTEMPT_SPEC, PAYMENT_SPEC)
