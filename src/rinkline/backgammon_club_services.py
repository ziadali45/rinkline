"""Service layer for backgammon_club: transactional logic.

Pips, cube, Crawford, and specs live in
``backgammon_club_domain``; this module keeps boards, players,
dice, matches, games, and rolls, closing a match in the
transaction that scores its deciding game.
"""

from __future__ import annotations

from rinkline import backgammon_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_board(store: Store, code: str, name: str, material: str) -> Record:
    """Register a board by its playing surface."""
    if material not in domain.BOARD_MATERIALS:
        raise ValidationError(f"material must be one of {', '.join(domain.BOARD_MATERIALS)}")
    return store.add("bg_boards", code=code, name=name, material=material)


def add_player(store: Store, code: str, name: str, email: str, rating: int) -> Record:
    """Register a player at a stated rating."""
    return store.add("bg_players", code=code, name=name, email=email, rating=rating)


def add_dice(store: Store, code: str, precision: int, diameter_tenths_mm: int) -> Record:
    """Register a dice set; precision dice are the club standard."""
    if precision not in (0, 1):
        raise ValidationError("precision is 1 for precision dice, 0 otherwise")
    return store.add(
        "bg_dice_sets", code=code, precision=precision, diameter_tenths_mm=diameter_tenths_mm
    )


def schedule_match(
    store: Store,
    board_id: int,
    player_id: int,
    opponent_id: int,
    starts_at: str,
    member_kind: str,
    target_points: int,
) -> Record:
    """Book a match to a stated points target."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "bg_matches",
            board_id=board_id,
            player_id=player_id,
            opponent_id=opponent_id,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=domain.match_fee_cents(member_kind),
            target_points=target_points,
        )


def start_match(store: Store, match_id: int) -> Record:
    """Roll for the opening: the match goes live."""
    with store.transaction():
        match = store.get("bg_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        board = store.get("bg_boards", int(match["board_id"]))
        if board["status"] != "in_service":
            raise ConflictError(f"board {board['code']} is {board['status']}")
        return store.transition("bg_matches", match_id, "playing")


def record_roll(
    store: Store,
    match_id: int,
    player_id: int,
    first_die: int,
    second_die: int,
    position: str,
    rolled_at: str,
) -> Record:
    """Record a roll against the position it was rolled from.

    The pip count is recomputed from the position spelling in
    the validator, so the race standing is derived, never
    typed, and doubles grant their four moves by the dice.
    """
    parse_ts(rolled_at, "rolled_at")
    moves = domain.dice_moves(first_die, second_die)
    with store.transaction():
        return store.add(
            "bg_rolls",
            match_id=match_id,
            player_id=player_id,
            first_die=first_die,
            second_die=second_die,
            moves=len(moves),
            position=position,
            pip_count=domain.pip_count(position),
            rolled_at=rolled_at,
        )


def offer_cube(store: Store, match_id: int, current_cube: int, taken: int) -> Record:
    """Price a double: taken plays on, dropped concedes the cube.

    The answer is a quote against the live match, not a write:
    a taken double names the new cube face, a drop names the
    points the doubler scores. The Crawford game refuses the
    double outright, as the game validator would.
    """
    if taken not in (0, 1):
        raise ValidationError("taken is 1 when the double is accepted, 0 on a drop")
    match = store.get("bg_matches", match_id)
    if match["status"] != "playing":
        raise ConflictError(f"match #{match_id} is {match['status']}")
    crawford = domain.is_crawford(
        int(match["player_points"]), int(match["opponent_points"]), int(match["target_points"])
    ) and not int(match["crawford_played"])
    if crawford:
        raise ConflictError("the Crawford game is played with the cube dead")
    doubled = domain.doubled_cube(current_cube)
    return {
        "match_id": match_id,
        "current_cube": current_cube,
        "doubled_cube": doubled,
        "taken": taken,
        "drop_points": 0 if taken else current_cube,
        "playing_for": doubled if taken else current_cube,
    }


def record_game(
    store: Store,
    match_id: int,
    winner_id: int,
    cube_value: int,
    loser_borne_off: int,
    loser_on_bar: int,
    loser_in_home: int,
    played_at: str,
) -> Record:
    """Record one game and close the match if it decides it.

    Kind and points are derived from the loser's checkers and
    the cube, in the validator and here alike. Scores are
    summed in SQL from the recorded games, the Crawford flag
    is set by the game that plays it, and reaching the target
    finishes the match in the same transaction.
    """
    parse_ts(played_at, "played_at")
    kind = domain.kind_for(loser_borne_off, loser_on_bar, loser_in_home)
    points = domain.game_points(kind, cube_value)
    with store.transaction():
        match = store.get("bg_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        crawford = domain.is_crawford(
            int(match["player_points"]),
            int(match["opponent_points"]),
            int(match["target_points"]),
        ) and not int(match["crawford_played"])
        played = store.count("bg_games", {"match_id": match_id, "status": "recorded"})
        row = store.add(
            "bg_games",
            match_id=match_id,
            game_number=played + 1,
            winner_id=winner_id,
            kind=kind,
            cube_value=cube_value,
            points=points,
            loser_borne_off=loser_borne_off,
            loser_on_bar=loser_on_bar,
            loser_in_home=loser_in_home,
            crawford=1 if crawford else 0,
            played_at=played_at,
        )
        scores = {
            side: store.sum_field(
                "bg_games",
                "points",
                {"match_id": match_id, "winner_id": int(match[side]), "status": "recorded"},
            )
            for side in ("player_id", "opponent_id")
        }
        closed = max(scores.values()) >= int(match["target_points"])
        changes: dict[str, object] = {
            "player_points": scores["player_id"],
            "opponent_points": scores["opponent_id"],
            "crawford_played": 1 if crawford or int(match["crawford_played"]) else 0,
        }
        if closed:
            store.transition("bg_matches", match_id, "finished", changes)
            winner = store.get("bg_players", winner_id)
            store.patch("bg_players", winner_id, matches_won=int(winner["matches_won"]) + 1)
        else:
            store.patch("bg_matches", match_id, **changes)
    row["player_points"] = scores["player_id"]
    row["opponent_points"] = scores["opponent_id"]
    row["match_closed"] = 1 if closed else 0
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the opening roll, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("bg_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} cannot cancel: {match['status']}")
        refund = domain.cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("bg_matches", match_id, "cancelled", {"refund_cents": refund})


def void_roll(store: Store, roll_id: int) -> Record:
    """Void a recorded roll of a playing match.

    A misread die is corrected by voiding the roll, never by
    editing it: the row stays as the audit trail and the
    position it claimed stops counting toward the register.
    """
    with store.transaction():
        roll = store.get("bg_rolls", roll_id)
        if roll["status"] != "recorded":
            raise ConflictError(f"roll #{roll_id} is {roll['status']}")
        match = store.get("bg_matches", int(roll["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        return store.transition("bg_rolls", roll_id, "void")
