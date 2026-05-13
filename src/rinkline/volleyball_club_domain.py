"""Domain layer for volleyball_club.

Constants and rules: rally-scored sets to twenty-five (fifteen
in the decider), net heights by division, the six-substitution
cap a set allows, libero registration, points ratio, fees,
validators, and specs. The transactional half lives in
``volleyball_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

DIVISIONS = ("men", "women", "mixed", "junior")
# Net height is the division's defining measurement, in whole
# millimetres so the register never rounds a centimetre away.
NET_HEIGHT_MM = {"men": 2_430, "women": 2_240, "mixed": 2_350, "junior": 2_120}
POSITIONS = ("setter", "outside", "middle", "opposite", "libero", "defensive")
MEMBER_KINDS = ("member", "guest", "junior")
MATCH_STATUSES = ("scheduled", "playing", "finished", "cancelled")
SETS_TO_WIN = 3
MAX_SETS = 5
SET_POINTS = 25
DECIDER_POINTS = 15
# Six substitutions a team a set; the libero swaps freely and is
# never counted against the cap.
SUBSTITUTION_CAP = 6
MIN_SQUAD = 6
# Court fee by division before the member share, in cents: the
# senior divisions book the full hall and officials' table.
DIVISION_FEE_CENTS = {"men": 2_400, "women": 2_400, "mixed": 1_800, "junior": 1_200}
MEMBER_BP = {"member": 10_000, "guest": 13_000, "junior": 5_000}
REFUND_TIERS = ((96, 8_500), (48, 5_000), (12, 2_000))


def set_target(set_number: int) -> int:
    """Points a set is played to: 25, or 15 in the fifth."""
    if not 1 <= set_number <= MAX_SETS:
        raise ValidationError("set_number must be 1-5")
    return DECIDER_POINTS if set_number == MAX_SETS else SET_POINTS


def set_winner(set_number: int, points_one: int, points_two: int) -> int:
    """1 or 2 for a finished set, 0 while it still runs.

    Rally scoring with no cap: at 24-all (14-all in the decider)
    the set runs until one team leads by two.
    """
    target = set_target(set_number)
    if points_one < 0 or points_two < 0:
        raise ValidationError("set points cannot be negative")
    high, low = max(points_one, points_two), min(points_one, points_two)
    if high >= target and high - low >= 2:
        return 1 if points_one > points_two else 2
    return 0


def valid_final_set(set_number: int, points_one: int, points_two: int) -> bool:
    """Whether a score could be the moment a set ended.

    25-23 and 27-25 are endings; 26-23 is not, because the set
    would already have closed at 25-23.
    """
    if not set_winner(set_number, points_one, points_two):
        return False
    target = set_target(set_number)
    high, low = max(points_one, points_two), min(points_one, points_two)
    if high == target:
        return low <= target - 2
    return low == high - 2 and low >= target - 1


def points_ratio_bp(points_won: int, points_lost: int) -> int:
    """Points ratio in basis points, exact integer arithmetic.

    League tables break set-ratio ties on points ratio; basis
    points keep the comparison exact without float drift. A team
    that has conceded nothing stands at the ceiling.
    """
    if points_won < 0 or points_lost < 0:
        raise ValidationError("points cannot be negative")
    if points_lost == 0:
        return 99_999 if points_won else 0
    return points_won * 10_000 // points_lost


def sets_ratio_bp(sets_won: int, sets_lost: int) -> int:
    """Sets ratio in basis points, the first league tiebreak."""
    return points_ratio_bp(sets_won, sets_lost)


def match_fee_cents(division: str, member_kind: str) -> int:
    """Exact match fee: division rate at the member share."""
    try:
        base = DIVISION_FEE_CENTS[division]
        share = MEMBER_BP[member_kind]
    except KeyError:
        raise ValidationError(
            f"division and member_kind must be {', '.join(DIVISIONS)} / {', '.join(MEMBER_KINDS)}"
        ) from None
    return base * share // 10_000


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled match fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_court(_store: Store, values: Record) -> None:
    division = str(values["division"])
    if int(values["net_height_mm"]) != NET_HEIGHT_MM[division]:
        raise ValidationError(f"a {division} net stands {NET_HEIGHT_MM[division]} mm high")


def _check_player(_store: Store, values: Record) -> None:
    # The libero wears the contrasting jersey and never captains:
    # the two flags together describe a registration that cannot
    # take the court as written.
    if int(values["is_libero"]) and int(values["is_captain"]):
        raise ValidationError("a libero cannot captain the team")
    if (values["position"] == "libero") != bool(int(values["is_libero"])):
        raise ValidationError("libero position and libero flag must agree")


def _check_match(store: Store, values: Record) -> None:
    if int(values["team_one_id"]) == int(values["team_two_id"]):
        raise ValidationError("a match needs two different teams")
    court = store.get("vb_courts", int(values["court_id"]))
    fee = match_fee_cents(str(court["division"]), str(values["member_kind"]))
    require_computed(values, "fee_cents", fee)
    if creating(values):
        if court["status"] != "in_service":
            raise ConflictError(f"court {court['code']} is {court['status']}")
        for key in ("team_one_id", "team_two_id"):
            team = store.get("vb_teams", int(values[key]))
            if team["status"] != "active":
                raise ConflictError(f"team {team['code']} is {team['status']}")
            if team["division"] != court["division"]:
                raise ValidationError(
                    f"team {team['code']} plays {team['division']}, "
                    f"the court is set for {court['division']}"
                )


def _check_set(store: Store, values: Record) -> None:
    number = int(values["set_number"])
    points_one, points_two = int(values["points_one"]), int(values["points_two"])
    if not valid_final_set(number, points_one, points_two):
        raise ValidationError(f"{points_one}-{points_two} is not a finished set {number} score")
    match = store.get("vb_matches", int(values["match_id"]))
    expected = int(match["team_one_id"]) if points_one > points_two else int(match["team_two_id"])
    require_computed(values, "winner_id", expected)
    if creating(values):
        store.get_in("vb_matches", int(match["id"]), ("playing",), "match")
        played = store.count("vb_sets", {"match_id": int(match["id"]), "status": "recorded"})
        if number != played + 1:
            raise ValidationError(f"next set is number {played + 1}")


def _check_substitution(store: Store, values: Record) -> None:
    match = store.get("vb_matches", int(values["match_id"]))
    team_id = int(values["team_id"])
    if team_id not in (int(match["team_one_id"]), int(match["team_two_id"])):
        raise ValidationError("the substituting team is not playing this match")
    for key in ("player_off_id", "player_on_id"):
        player = store.get("vb_players", int(values[key]))
        if int(player["team_id"]) != team_id:
            raise ValidationError(f"player {player['code']} is not on that team")
    if int(values["player_off_id"]) == int(values["player_on_id"]):
        raise ValidationError("a substitution needs two different players")
    if creating(values):
        store.get_in("vb_matches", int(match["id"]), ("playing",), "match")
        # Libero swaps are free; every other change spends one of the
        # six substitutions the set allows this team.
        if not int(values["libero_swap"]):
            used = store.count(
                "vb_substitutions",
                {
                    "match_id": int(match["id"]),
                    "team_id": team_id,
                    "set_number": int(values["set_number"]),
                    "libero_swap": 0,
                    "status": "recorded",
                },
            )
            if used >= SUBSTITUTION_CAP:
                raise ConflictError(f"team has used its {SUBSTITUTION_CAP} substitutions this set")


COURT_SPEC = spec(
    "vb_courts",
    code=text(max_length=20),
    name=text(max_length=80),
    division=text(choices=DIVISIONS),
    net_height_mm=count(minimum=1_000, maximum=3_000),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    validate=_check_court,
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
TEAM_SPEC = spec(
    "vb_teams",
    code=text(max_length=20),
    name=text(max_length=80),
    division=text(choices=DIVISIONS),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
PLAYER_SPEC = spec(
    "vb_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    team_id=ref(),
    position=text(choices=POSITIONS),
    shirt_number=count(minimum=1, maximum=99),
    is_libero=flag(),
    is_captain=flag(),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_check_player,
)
MATCH_SPEC = spec(
    "vb_matches",
    court_id=ref(),
    team_one_id=ref(),
    team_two_id=ref(),
    starts_at=stamp(),
    fee_cents=money(),
    member_kind=text(choices=MEMBER_KINDS),
    refund_cents=money(default=0),
    sets_one=count(minimum=0, maximum=3, default=0),
    sets_two=count(minimum=0, maximum=3, default=0),
    winner_id=count(minimum=0, maximum=10_000_000, default=0),
    status=status("scheduled", MATCH_STATUSES),
    transitions={
        "scheduled": ("playing", "cancelled"),
        "playing": ("finished", "cancelled"),
    },
    validate=_check_match,
)
SET_SPEC = spec(
    "vb_sets",
    match_id=ref(),
    set_number=count(minimum=1, maximum=5),
    played_at=stamp(),
    points_one=count(minimum=0, maximum=99),
    points_two=count(minimum=0, maximum=99),
    winner_id=count(minimum=1, maximum=10_000_000),
    minutes_played=count(minimum=0, maximum=180),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_set,
)
SUBSTITUTION_SPEC = spec(
    "vb_substitutions",
    match_id=ref(),
    team_id=ref(),
    set_number=count(minimum=1, maximum=5),
    player_off_id=ref(),
    player_on_id=ref(),
    libero_swap=flag(),
    score_one=count(minimum=0, maximum=99),
    score_two=count(minimum=0, maximum=99),
    made_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_substitution,
)


def quote_volleyball(division: str, member_kind: str, points_won: int, points_lost: int) -> Record:
    """Exact fee, net height, and the points ratio at a scoreline."""
    return {
        "division": division,
        "fee_cents": match_fee_cents(division, member_kind),
        "net_height_mm": NET_HEIGHT_MM.get(division, 0),
        "sets_to_win": SETS_TO_WIN,
        "points_ratio_bp": points_ratio_bp(points_won, points_lost),
    }


SPECS = specs_of(COURT_SPEC, TEAM_SPEC, PLAYER_SPEC, MATCH_SPEC, SET_SPEC, SUBSTITUTION_SPEC)
