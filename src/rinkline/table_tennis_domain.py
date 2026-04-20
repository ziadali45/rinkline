"""Domain layer for table_tennis.

Constants and rules: eleven-point games with deuce, serve
rotation, best-of match shape, the expedite rule, bat covering
legality, rating movement, fees, validators, and specs. The
transactional half lives in ``table_tennis_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

STYLES = ("shakehand", "penhold", "chopper", "blocker")
MEMBER_KINDS = ("member", "guest", "junior")
PLAYER_STATUSES = ("active", "suspended", "retired")
MATCH_STATUSES = ("scheduled", "playing", "finished", "cancelled")
RUBBER_KINDS = ("inverted", "short_pips", "long_pips", "anti_spin")
RUBBER_COLOURS = ("black", "red", "blue", "green", "pink", "violet")
BEST_OF = (3, 5, 7)
GAME_POINTS = 11
DEUCE_POINTS = 10
# A competition net stands 15.25 cm; tenths of a millimetre keep
# that exact in integer arithmetic.
NET_HEIGHT_TENTHS_MM = 1_525
MAX_COVERING_TENTHS_MM = 40
EXPEDITE_MINUTES = 10
EXPEDITE_POINT_CEILING = 18
# Match fee by best-of length before the member share, in cents.
BEST_OF_FEE_CENTS = {3: 400, 5: 550, 7: 700}
MEMBER_BP = {"member": 10_000, "guest": 15_000, "junior": 5_000}
REFUND_TIERS = ((48, 8_000), (12, 4_000), (2, 2_000))
# Rating points by the loser's rating advantage band, widest last.
RATING_BANDS = ((24, 8), (99, 10), (199, 13), (299, 16), (10_000, 20))


def game_winner(points_one: int, points_two: int) -> int:
    """1 or 2 for a finished game, 0 while it still runs.

    Eleven points with a two-point margin; at ten-all the game
    runs until one player leads by two, however long that takes.
    """
    if points_one < 0 or points_two < 0:
        raise ValidationError("game points cannot be negative")
    high, low = max(points_one, points_two), min(points_one, points_two)
    if high >= GAME_POINTS and high - low >= 2:
        return 1 if points_one > points_two else 2
    return 0


def valid_final_score(points_one: int, points_two: int) -> bool:
    """Whether a score could be the moment a game ended.

    11-9 and 14-12 are endings; 12-9 is not, because the game
    would already have closed at 11-9, and 11-10 still runs.
    """
    winner = game_winner(points_one, points_two)
    if not winner:
        return False
    high, low = max(points_one, points_two), min(points_one, points_two)
    if high == GAME_POINTS:
        return low <= DEUCE_POINTS - 1
    return low == high - 2 and low >= DEUCE_POINTS


def next_server(points_one: int, points_two: int, first_server: int) -> int:
    """Who serves the next point from the current score.

    Service changes every two points, and every single point
    once both players stand at ten or beyond.
    """
    if first_server not in (1, 2):
        raise ValidationError("first_server is 1 or 2")
    if points_one < 0 or points_two < 0:
        raise ValidationError("game points cannot be negative")
    played = points_one + points_two
    if points_one >= DEUCE_POINTS and points_two >= DEUCE_POINTS:
        changes = DEUCE_POINTS + (played - 2 * DEUCE_POINTS)
    else:
        changes = played // 2
    return first_server if changes % 2 == 0 else 3 - first_server


def games_to_win(best_of: int) -> int:
    """Games a player needs to close a best-of match."""
    if best_of not in BEST_OF:
        raise ValidationError("best_of must be 3, 5, or 7")
    return best_of // 2 + 1


def expedite_applies(points_one: int, points_two: int, minutes_played: int) -> bool:
    """The expedite rule: ten minutes gone, under eighteen points."""
    if points_one < 0 or points_two < 0 or minutes_played < 0:
        raise ValidationError("points and minutes cannot be negative")
    return minutes_played >= EXPEDITE_MINUTES and points_one + points_two < EXPEDITE_POINT_CEILING


def rating_delta(winner_rating: int, loser_rating: int) -> int:
    """Points the winner takes, by how far above them the loser stood."""
    advantage = loser_rating - winner_rating
    for ceiling, points in RATING_BANDS:
        if advantage <= ceiling:
            return points
    raise AssertionError("rating bands cover every gap")  # pragma: no cover


def match_fee_cents(best_of: int, member_kind: str) -> int:
    """Exact match fee: best-of length at the member share."""
    if best_of not in BEST_OF_FEE_CENTS:
        raise ValidationError("best_of must be 3, 5, or 7")
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return BEST_OF_FEE_CENTS[best_of] * MEMBER_BP[member_kind] // 10_000


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled match fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_table(_store: Store, values: Record) -> None:
    if int(values["net_height_tenths_mm"]) != NET_HEIGHT_TENTHS_MM:
        raise ValidationError("a competition net stands 15.25 cm high")


def _check_bat(_store: Store, values: Record) -> None:
    if values["forehand_colour"] == values["backhand_colour"]:
        raise ValidationError("the two rubber colours must differ")
    if "black" not in (values["forehand_colour"], values["backhand_colour"]):
        raise ValidationError("one side of the bat must be black")
    if int(values["covering_tenths_mm"]) > MAX_COVERING_TENTHS_MM:
        raise ValidationError("covering passes the four-millimetre ceiling")


def _check_match(store: Store, values: Record) -> None:
    if int(values["player_one_id"]) == int(values["player_two_id"]):
        raise ValidationError("a match needs two different players")
    fee = match_fee_cents(int(values["best_of"]), str(values["member_kind"]))
    require_computed(values, "fee_cents", fee)
    if creating(values):
        table = store.get("tt_tables", int(values["table_id"]))
        if table["status"] != "in_service":
            raise ConflictError(f"table {table['code']} is {table['status']}")
        for key in ("player_one_id", "player_two_id"):
            player = store.get("tt_players", int(values[key]))
            if player["status"] != "active":
                raise ConflictError(f"player {player['code']} is {player['status']}")


def _check_game(store: Store, values: Record) -> None:
    points_one, points_two = int(values["points_one"]), int(values["points_two"])
    if not valid_final_score(points_one, points_two):
        raise ValidationError(f"{points_one}-{points_two} is not a finished game score")
    match = store.get("tt_matches", int(values["match_id"]))
    expected_winner = (
        int(match["player_one_id"]) if points_one > points_two else int(match["player_two_id"])
    )
    require_computed(values, "winner_id", expected_winner)
    if int(values["expedite"]) != (
        1 if expedite_applies(points_one, points_two, int(values["minutes_played"])) else 0
    ):
        raise ValidationError("expedite flag must match points and minutes")
    if not creating(values):
        return
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    played = store.count("tt_games", {"match_id": int(match["id"]), "status": "recorded"})
    if int(values["game_number"]) != played + 1:
        raise ValidationError(f"next game is number {played + 1}")


TABLE_SPEC = spec(
    "tt_tables",
    code=text(max_length=20),
    name=text(max_length=80),
    top_thickness_mm=count(minimum=10, maximum=40),
    net_height_tenths_mm=count(minimum=1_000, maximum=2_000),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_table,
)
PLAYER_SPEC = spec(
    "tt_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    rating=count(minimum=0, maximum=3_000),
    style=text(choices=STYLES),
    status=status("active", PLAYER_STATUSES),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
BAT_SPEC = spec(
    "tt_bats",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    rubber_kind=text(choices=RUBBER_KINDS),
    forehand_colour=text(choices=RUBBER_COLOURS),
    backhand_colour=text(choices=RUBBER_COLOURS),
    covering_tenths_mm=count(minimum=1, maximum=100),
    blade_plies=count(minimum=3, maximum=9),
    status=status("in_bag", ("in_bag", "lost", "retired")),
    unique=("code",),
    transitions={"in_bag": ("lost", "retired"), "lost": ("in_bag", "retired")},
    validate=_check_bat,
)
MATCH_SPEC = spec(
    "tt_matches",
    table_id=ref(),
    player_one_id=ref(),
    player_two_id=ref(),
    member_kind=text(choices=MEMBER_KINDS),
    best_of=count(minimum=3, maximum=7),
    starts_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    games_one=count(minimum=0, maximum=4, default=0),
    games_two=count(minimum=0, maximum=4, default=0),
    winner_id=count(minimum=0, maximum=10_000_000, default=0),
    status=status("scheduled", MATCH_STATUSES),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
GAME_SPEC = spec(
    "tt_games",
    match_id=ref(),
    game_number=count(minimum=1, maximum=7),
    points_one=count(minimum=0, maximum=99),
    points_two=count(minimum=0, maximum=99),
    winner_id=count(minimum=1, maximum=10_000_000),
    minutes_played=count(minimum=0, maximum=120),
    expedite=flag(),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_game,
)


def quote_table_tennis(best_of: int, member_kind: str, points_one: int, points_two: int) -> Record:
    """Exact fee, games needed, and who serves next at a score."""
    return {
        "best_of": best_of,
        "fee_cents": match_fee_cents(best_of, member_kind),
        "games_to_win": games_to_win(best_of),
        "next_server": next_server(points_one, points_two, 1),
        "game_winner": game_winner(points_one, points_two),
    }


SPECS = specs_of(TABLE_SPEC, PLAYER_SPEC, BAT_SPEC, MATCH_SPEC, GAME_SPEC)
