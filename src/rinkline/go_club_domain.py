"""Domain layer for go_club: ranks, komi, coordinates, scoring.

Constants and rules: board sizes, kyu/dan rank values, handicap
stones and the komi that follows them, move coordinates (the
letter I is skipped, as on a real goban), territory scoring in
exact half-points, fees, validators, and specs. Scores are
counted in half-points throughout so 6.5 komi never becomes a
float. The transactional half lives in ``go_club_services`` and
positions in ``go_club_reports``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.go_club_scoring import BOARD_SIZES as BOARD_SIZES
from rinkline.go_club_scoring import BOARD_WOODS as BOARD_WOODS
from rinkline.go_club_scoring import COLUMNS as COLUMNS
from rinkline.go_club_scoring import EVEN_KOMI_HALF_POINTS as EVEN_KOMI_HALF_POINTS
from rinkline.go_club_scoring import GO_FEE_CENTS as GO_FEE_CENTS
from rinkline.go_club_scoring import HANDICAP_KOMI_HALF_POINTS as HANDICAP_KOMI_HALF_POINTS
from rinkline.go_club_scoring import MAX_HANDICAP_STONES as MAX_HANDICAP_STONES
from rinkline.go_club_scoring import MEMBER_KINDS as MEMBER_KINDS
from rinkline.go_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.go_club_scoring import RESULT_KINDS as RESULT_KINDS
from rinkline.go_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.go_club_scoring import clock_share_bp as clock_share_bp
from rinkline.go_club_scoring import coordinate_name as coordinate_name
from rinkline.go_club_scoring import first_colour as first_colour
from rinkline.go_club_scoring import handicap_placement as handicap_placement
from rinkline.go_club_scoring import handicap_stones as handicap_stones
from rinkline.go_club_scoring import komi_half_points as komi_half_points
from rinkline.go_club_scoring import match_fee_cents as match_fee_cents
from rinkline.go_club_scoring import parse_coordinate as parse_coordinate
from rinkline.go_club_scoring import prisoner_swing as prisoner_swing
from rinkline.go_club_scoring import rank_gap_text as rank_gap_text
from rinkline.go_club_scoring import rank_value as rank_value
from rinkline.go_club_scoring import result_text as result_text
from rinkline.go_club_scoring import score_half_points as score_half_points
from rinkline.go_club_scoring import score_margin_band as score_margin_band
from rinkline.go_club_scoring import territory_share_bp as territory_share_bp
from rinkline.go_club_scoring import thinking_seconds as thinking_seconds
from rinkline.go_club_scoring import winner_by_score as winner_by_score
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of


def _playing_match(store: Store, match_id: int) -> Record:
    """The pairing, refused unless stones are being placed."""
    match = store.get("go_matches", match_id)
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    return match


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    if int(values["black_id"]) == int(values["white_id"]):
        raise ValidationError("a player cannot play themselves")
    if not creating(values):
        return
    board = store.get("go_boards", int(values["board_id"]))
    if board["status"] != "in_service":
        raise ConflictError(f"board {board['code']} is {board['status']}")
    ranks = []
    for key in ("black_id", "white_id"):
        player = store.get("go_players", int(values[key]))
        if player["status"] != "active":
            raise ConflictError(f"player {player['code']} is {player['status']}")
        ranks.append(str(player["rank"]))
    stones = handicap_stones(ranks[0], ranks[1])
    require_computed(values, "handicap_stones", stones)
    require_computed(values, "komi_half_points", komi_half_points(stones))


def _check_move(store: Store, values: Record) -> None:
    if not creating(values):
        return
    match = _playing_match(store, int(values["match_id"]))
    board = store.get("go_boards", int(match["board_id"]))
    parse_coordinate(str(values["coordinate"]), int(board["board_size"]))
    played = store.count("go_moves", {"match_id": int(values["match_id"]), "status": "recorded"})
    if int(values["move_number"]) != played + 1:
        raise ValidationError(f"next move is number {played + 1}")
    opening = first_colour(int(match["handicap_stones"]))
    expected = opening if played % 2 == 0 else ("white" if opening == "black" else "black")
    if values["colour"] != expected:
        raise ValidationError(f"move {played + 1} belongs to {expected}")
    previous = store.latest(
        "go_moves", where={"match_id": int(values["match_id"]), "status": "recorded"}, order="id"
    )
    # Ko: a single stone just captured may not be recaptured on
    # the very next move at the same intersection.
    if (
        previous is not None
        and int(previous["captures"]) == 1
        and str(previous["coordinate"]).upper() == str(values["coordinate"]).upper()
        and int(values["captures"]) == 1
    ):
        raise ValidationError("ko: play elsewhere before recapturing")


def _check_result(store: Store, values: Record) -> None:
    black = score_half_points(int(values["black_territory"]), int(values["black_prisoners"]))
    white = score_half_points(
        int(values["white_territory"]),
        int(values["white_prisoners"]),
        int(values["komi_half_points"]),
    )
    require_computed(values, "black_half_points", black)
    require_computed(values, "white_half_points", white)
    if values["kind"] == "score":
        winner, margin = winner_by_score(black, white)
        if values["winner_colour"] != winner:
            raise ValidationError("winner_colour is computed from the count")
        require_computed(values, "margin_half_points", margin)
    if not creating(values):
        return
    match = _playing_match(store, int(values["match_id"]))
    require_computed(values, "komi_half_points", int(match["komi_half_points"]))


MATCH_SPEC = spec(
    "go_matches",
    board_id=ref(),
    black_id=ref(),
    white_id=ref(),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    starts_at=stamp(),
    handicap_stones=count(minimum=0, maximum=MAX_HANDICAP_STONES, default=0),
    komi_half_points=count(minimum=0, maximum=EVEN_KOMI_HALF_POINTS, default=0),
    main_minutes=count(minimum=0, maximum=600),
    byoyomi_periods=count(minimum=0, maximum=10, default=0),
    byoyomi_seconds=count(minimum=0, maximum=300, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
BOARD_SPEC = spec(
    "go_boards",
    code=text(max_length=20),
    name=text(max_length=80),
    board_size=count(minimum=9, maximum=19),
    wood=text(choices=BOARD_WOODS),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
PLAYER_SPEC = spec(
    "go_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    rank=text(max_length=4),
    wins=count(minimum=0, maximum=100_000, default=0),
    status=status("active", ("active", "suspended", "retired")),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    unique=("code", "email"),
)
STONE_SET_SPEC = spec(
    "go_stone_sets",
    code=text(max_length=20),
    material=text(choices=("slate_shell", "glass", "plastic")),
    diameter_tenths_mm=count(minimum=200, maximum=230),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
MOVE_SPEC = spec(
    "go_moves",
    match_id=ref(),
    move_number=count(minimum=1, maximum=1_000),
    colour=text(choices=("black", "white")),
    coordinate=text(max_length=4),
    captures=count(minimum=0, maximum=361, default=0),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_move,
)
RESULT_SPEC = spec(
    "go_results",
    match_id=ref(),
    kind=text(choices=RESULT_KINDS),
    black_territory=count(minimum=0, maximum=361, default=0),
    white_territory=count(minimum=0, maximum=361, default=0),
    black_prisoners=count(minimum=0, maximum=361, default=0),
    white_prisoners=count(minimum=0, maximum=361, default=0),
    komi_half_points=count(minimum=0, maximum=EVEN_KOMI_HALF_POINTS, default=0),
    black_half_points=count(minimum=0, maximum=722, default=0),
    white_half_points=count(minimum=0, maximum=722, default=0),
    winner_colour=text(choices=("black", "white")),
    margin_half_points=count(minimum=0, maximum=722, default=0),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_result,
)


def quote_go(black_rank: str, white_rank: str, member_kind: str) -> Record:
    """Handicap, komi, first move, and fee for a pairing."""
    stones = handicap_stones(black_rank, white_rank)
    return {
        "handicap_stones": stones,
        "komi_half_points": komi_half_points(stones),
        "first_colour": first_colour(stones),
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = specs_of(BOARD_SPEC, PLAYER_SPEC, STONE_SET_SPEC, MATCH_SPEC, MOVE_SPEC, RESULT_SPEC)
