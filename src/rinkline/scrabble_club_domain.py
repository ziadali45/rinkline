"""Domain layer for scrabble_club.

Constants and rules: English tile values, blank and premium
arithmetic, the fifty-point bingo, clock and rack penalties,
rating movement, divisions, fees, validators, and specs. The
transactional half lives in ``scrabble_club_services``.
"""

from __future__ import annotations

from collections import Counter

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

DIVISIONS = ("open", "a", "b", "c")
MEMBER_KINDS = ("member", "guest", "junior")
BOARD_KINDS = ("tournament", "club", "travel")
PLAYER_STATUSES = ("active", "suspended", "retired")
GAME_STATUSES = ("scheduled", "playing", "finished", "cancelled")
# English tile values; the two blanks score nothing and are
# declared by naming the letter each blank stands for.
LETTER_POINTS = {
    **dict.fromkeys("EAIONRTLSU", 1),
    **dict.fromkeys("DG", 2),
    **dict.fromkeys("BCMP", 3),
    **dict.fromkeys("FHVWY", 4),
    "K": 5,
    **dict.fromkeys("JX", 8),
    **dict.fromkeys("QZ", 10),
}
BINGO_POINTS = 50
RACK_TILES = 7
SET_TILES = 100
SET_BLANKS = 2
CHALLENGE_PENALTY_POINTS = 5
# Game fee by division before the member-kind share, in cents.
DIVISION_FEE_CENTS = {"open": 800, "a": 650, "b": 500, "c": 350}
MEMBER_BP = {"member": 10_000, "guest": 15_000, "junior": 5_000}
REFUND_TIERS = ((72, 9_000), (24, 5_000), (4, 2_500))
WORD_MULTIPLIERS = (1, 2, 3, 4, 6, 9)


def division_for_rating(rating: int) -> str:
    """Division a rating seeds into, open at the top."""
    if not 0 <= rating <= 2_500:
        raise ValidationError("rating must sit between 0 and 2500")
    if rating >= 1_800:
        return "open"
    if rating >= 1_400:
        return "a"
    return "b" if rating >= 1_000 else "c"


def _letters(word: str, label: str) -> str:
    cleaned = word.strip().upper()
    if not cleaned.isalpha() or not cleaned.isascii():
        raise ValidationError(f"{label} must hold plain A-Z letters")
    return cleaned


def rack_points(rack: str) -> int:
    """Tile value left on a rack; ``?`` is an unplayed blank."""
    cleaned = rack.strip().upper()
    if len(cleaned) > RACK_TILES or any(
        letter != "?" and letter not in LETTER_POINTS for letter in cleaned
    ):
        raise ValidationError("rack holds at most seven tiles, blanks as ?")
    return sum(LETTER_POINTS.get(letter, 0) for letter in cleaned)


def play_score(
    word: str,
    blank_letters: str,
    letter_premiums: str,
    word_multiplier: int,
    tiles_used: int,
) -> int:
    """Exact score of one play from its stated premiums.

    ``letter_premiums`` is one digit per letter (1 plain, 2 double
    letter, 3 triple letter); blanks named in ``blank_letters``
    score zero however rich the square. Using all seven rack
    tiles adds the bingo after the word multiplier, never before.
    """
    cleaned = _letters(word, "word")
    if not 2 <= len(cleaned) <= 15:
        raise ValidationError("a play runs two to fifteen letters")
    blanks = blank_letters.strip().upper()
    if len(blanks) > SET_BLANKS or (blanks and not blanks.isalpha()):
        raise ValidationError("at most two blanks, named by their letters")
    if Counter(blanks) - Counter(cleaned):
        raise ValidationError("blank letters must sit inside the word")
    if len(letter_premiums) != len(cleaned) or any(digit not in "123" for digit in letter_premiums):
        raise ValidationError("letter premiums are one 1/2/3 digit per letter")
    if word_multiplier not in WORD_MULTIPLIERS:
        raise ValidationError("word multiplier must be 1, 2, 3, 4, 6, or 9")
    if not 1 <= tiles_used <= RACK_TILES or tiles_used > len(cleaned):
        raise ValidationError("tiles used sit between one and the rack")
    blank_left = Counter(blanks)
    total = 0
    for letter, digit in zip(cleaned, letter_premiums, strict=True):
        if blank_left[letter]:
            blank_left[letter] -= 1
            continue
        total += LETTER_POINTS[letter] * int(digit)
    score = total * word_multiplier
    return score + BINGO_POINTS if tiles_used == RACK_TILES else score


def clock_penalty_points(overtime_seconds: int) -> int:
    """Ten points per started minute over the clock."""
    if overtime_seconds < 0:
        raise ValidationError("overtime cannot be negative")
    return 10 * -(-overtime_seconds // 60)


def rating_delta(winner_rating: int, loser_rating: int, margin: int) -> int:
    """Points the winner takes: margin plus an upset bonus."""
    if margin < 0:
        raise ValidationError("margin cannot be negative")
    upset = min(20, max(0, loser_rating - winner_rating) // 25)
    return 16 + min(24, margin // 25) + upset


def game_fee_cents(division: str, member_kind: str) -> int:
    """Exact game fee: division base at the member share."""
    if division not in DIVISION_FEE_CENTS:
        raise ValidationError(f"division must be one of {', '.join(DIVISIONS)}")
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return DIVISION_FEE_CENTS[division] * MEMBER_BP[member_kind] // 10_000


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled game fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_player(_store: Store, values: Record) -> None:
    expected = division_for_rating(int(values["rating"]))
    if values["division"] != expected:
        raise ValidationError(f"division must be the computed {expected}")


def _check_set(_store: Store, values: Record) -> None:
    if int(values["tiles_count"]) != SET_TILES or int(values["blank_count"]) != SET_BLANKS:
        raise ValidationError("a full set holds 100 tiles with two blanks")


def _check_game(store: Store, values: Record) -> None:
    if int(values["player_one_id"]) == int(values["player_two_id"]):
        raise ValidationError("a game needs two different players")
    fee = game_fee_cents(str(values["division"]), str(values["member_kind"]))
    require_computed(values, "fee_cents", fee)
    if creating(values):
        for key in ("player_one_id", "player_two_id"):
            player = store.get("scrabble_players", int(values[key]))
            if player["status"] != "active":
                raise ConflictError(f"player {player['code']} is {player['status']}")


def _check_play(store: Store, values: Record) -> None:
    score = play_score(
        str(values["word"]),
        str(values["blank_letters"]),
        str(values["letter_premiums"]),
        int(values["word_multiplier"]),
        int(values["tiles_used"]),
    )
    require_computed(values, "score_points", score)
    if int(values["bingo"]) != (1 if int(values["tiles_used"]) == RACK_TILES else 0):
        raise ValidationError("bingo flag must match the tiles used")
    if not creating(values):
        return
    game = store.get("scrabble_games", int(values["game_id"]))
    if game["status"] != "playing":
        raise ConflictError(f"game #{game['id']} is {game['status']}")
    if int(values["player_id"]) not in (int(game["player_one_id"]), int(game["player_two_id"])):
        raise ValidationError("that player is not in this game")


PLAYER_SPEC = spec(
    "scrabble_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    rating=count(minimum=0, maximum=2_500),
    division=text(choices=DIVISIONS),
    status=status("active", PLAYER_STATUSES),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_check_player,
)
SET_SPEC = spec(
    "scrabble_sets",
    code=text(max_length=20),
    board_kind=text(choices=BOARD_KINDS),
    tiles_count=count(minimum=1, maximum=200),
    blank_count=count(minimum=0, maximum=10),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_set,
)
GAME_SPEC = spec(
    "scrabble_games",
    player_one_id=ref(),
    player_two_id=ref(),
    division=text(choices=DIVISIONS),
    member_kind=text(choices=MEMBER_KINDS),
    starts_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    score_one=count(minimum=-500, maximum=2_000, default=0),
    score_two=count(minimum=-500, maximum=2_000, default=0),
    winner_id=count(minimum=0, maximum=10_000_000, default=0),
    status=status("scheduled", GAME_STATUSES),
    transitions={
        "scheduled": ("playing", "cancelled"),
        "playing": ("finished", "cancelled"),
    },
    validate=_check_game,
)
PLAY_SPEC = spec(
    "scrabble_plays",
    game_id=ref(),
    player_id=ref(),
    word=text(max_length=15),
    blank_letters=text(max_length=2, required=False, default=""),
    letter_premiums=text(max_length=15),
    word_multiplier=count(minimum=1, maximum=9),
    tiles_used=count(minimum=1, maximum=7),
    score_points=count(minimum=0, maximum=1_500),
    bingo=flag(),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_play,
)
CHALLENGE_SPEC = spec(
    "scrabble_challenges",
    play_id=ref(),
    challenger_id=ref(),
    upheld=flag(),
    penalty_points=count(minimum=0, maximum=100),
    decided_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)


def quote_scrabble(division: str, member_kind: str, word: str, tiles_used: int) -> Record:
    """Exact fee and the plain-square score of a stated word."""
    return {
        "division": division,
        "fee_cents": game_fee_cents(division, member_kind),
        "word": word.strip().upper(),
        "plain_score": play_score(word, "", "1" * len(word.strip()), 1, tiles_used),
    }


SPECS = specs_of(PLAYER_SPEC, SET_SPEC, GAME_SPEC, PLAY_SPEC, CHALLENGE_SPEC)
