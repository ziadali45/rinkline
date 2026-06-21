"""Service layer for go_club: transactional logic.

Ranks, komi, coordinates, and specs live in ``go_club_domain``;
this module keeps boards, players, stone sets, matches, moves,
and results, closing a match in the transaction that records
its result and crediting the winner's register with it.
"""

from __future__ import annotations

from rinkline import go_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_board(store: Store, code: str, name: str, board_size: int, wood: str) -> Record:
    """Register a goban by size and wood."""
    if board_size not in domain.BOARD_SIZES:
        raise ValidationError(f"board_size must be one of {domain.BOARD_SIZES}")
    if wood not in domain.BOARD_WOODS:
        raise ValidationError(f"wood must be one of {', '.join(domain.BOARD_WOODS)}")
    return store.add("go_boards", code=code, name=name, board_size=board_size, wood=wood)


def add_player(store: Store, code: str, name: str, email: str, rank: str) -> Record:
    """Register a player at a stated kyu or dan rank."""
    domain.rank_value(rank)
    return store.add("go_players", code=code, name=name, email=email, rank=rank.lower())


def add_stone_set(store: Store, code: str, material: str, diameter_tenths_mm: int) -> Record:
    """Register a set of stones by material and diameter."""
    return store.add(
        "go_stone_sets", code=code, material=material, diameter_tenths_mm=diameter_tenths_mm
    )


def schedule_match(
    store: Store,
    board_id: int,
    black_id: int,
    white_id: int,
    starts_at: str,
    member_kind: str,
    main_minutes: int,
    byoyomi_periods: int,
    byoyomi_seconds: int,
) -> Record:
    """Book a match; handicap and komi follow the register.

    Both are derived here from the two ranks and re-derived by
    the match validator, so neither can be negotiated at the
    board on the night.
    """
    parse_ts(starts_at, "starts_at")
    domain.thinking_seconds(main_minutes, byoyomi_periods, byoyomi_seconds)
    with store.transaction():
        black = store.get("go_players", black_id)
        white = store.get("go_players", white_id)
        stones = domain.handicap_stones(str(black["rank"]), str(white["rank"]))
        return store.add(
            "go_matches",
            board_id=board_id,
            black_id=black_id,
            white_id=white_id,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=domain.match_fee_cents(member_kind),
            handicap_stones=stones,
            komi_half_points=domain.komi_half_points(stones),
            main_minutes=main_minutes,
            byoyomi_periods=byoyomi_periods,
            byoyomi_seconds=byoyomi_seconds,
        )


def start_match(store: Store, match_id: int) -> Record:
    """Place the handicap stones: the match goes live."""
    with store.transaction():
        match = store.get("go_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        board = store.get("go_boards", int(match["board_id"]))
        if board["status"] != "in_service":
            raise ConflictError(f"goban {board['code']} is {board['status']}")
        row = store.transition("go_matches", match_id, "playing")
    row["first_colour"] = domain.first_colour(int(match["handicap_stones"]))
    return row


def record_move(
    store: Store, match_id: int, colour: str, coordinate: str, captures: int, played_at: str
) -> Record:
    """Record one move; alternation and ko are validator-checked.

    The move number is counted in SQL from the recorded moves
    inside the transaction, and the validator re-derives whose
    turn it is from the handicap, so a scoresheet cannot skip
    a turn or recapture through a ko.
    """
    parse_ts(played_at, "played_at")
    if colour not in ("black", "white"):
        raise ValidationError("colour must be black or white")
    with store.transaction():
        match = store.get("go_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        board = store.get("go_boards", int(match["board_id"]))
        column, row_index = domain.parse_coordinate(coordinate, int(board["board_size"]))
        played = store.count("go_moves", {"match_id": match_id, "status": "recorded"})
        row = store.add(
            "go_moves",
            match_id=match_id,
            move_number=played + 1,
            colour=colour,
            coordinate=coordinate.upper(),
            captures=captures,
            played_at=played_at,
        )
    row["column"] = column
    row["row"] = row_index
    return row


def record_result(
    store: Store,
    match_id: int,
    kind: str,
    black_territory: int,
    white_territory: int,
    black_prisoners: int,
    white_prisoners: int,
    winner_colour: str,
    recorded_at: str,
) -> Record:
    """Record the result and close the match in one transaction.

    A scored game derives its winner from territory, prisoners,
    and the match's komi in exact half-points; resignation,
    timeout, and forfeit name the winner directly and carry no
    margin. Either way the winner's register gains the win in
    the same transaction that finishes the match.
    """
    parse_ts(recorded_at, "recorded_at")
    if kind not in domain.RESULT_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(domain.RESULT_KINDS)}")
    if winner_colour not in ("black", "white"):
        raise ValidationError("winner_colour must be black or white")
    with store.transaction():
        match = store.get("go_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        komi = int(match["komi_half_points"])
        black_half = domain.score_half_points(black_territory, black_prisoners)
        white_half = domain.score_half_points(white_territory, white_prisoners, komi)
        if kind == "score":
            winner, margin = domain.winner_by_score(black_half, white_half)
            if winner != winner_colour:
                raise ValidationError(f"the count gives the game to {winner}")
        else:
            winner, margin = winner_colour, 0
        row = store.add(
            "go_results",
            match_id=match_id,
            kind=kind,
            black_territory=black_territory,
            white_territory=white_territory,
            black_prisoners=black_prisoners,
            white_prisoners=white_prisoners,
            komi_half_points=komi,
            black_half_points=black_half,
            white_half_points=white_half,
            winner_colour=winner,
            margin_half_points=margin,
            recorded_at=recorded_at,
        )
        store.transition("go_matches", match_id, "finished")
        winner_id = int(match["black_id"]) if winner == "black" else int(match["white_id"])
        player = store.get("go_players", winner_id)
        store.patch("go_players", winner_id, wins=int(player["wins"]) + 1)
    row["winner_id"] = winner_id
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the first move, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("go_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} cannot cancel: {match['status']}")
        refund_cents = domain.cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        changes = {"refund_cents": refund_cents}
        return store.transition("go_matches", match_id, "cancelled", changes)


def void_move(store: Store, move_id: int) -> Record:
    """Void the latest recorded move of a playing match.

    Only the last move may be taken back: voiding an earlier
    one would leave the alternation and ko checks describing a
    game that never happened. The voided row stays as the
    audit trail, and the next move reuses its number.
    """
    with store.transaction():
        move = store.get("go_moves", move_id)
        if move["status"] != "recorded":
            raise ConflictError(f"move #{move_id} is {move['status']}")
        match = store.get("go_matches", int(move["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            "go_moves",
            where={"match_id": int(move["match_id"]), "status": "recorded"},
            order="move_number",
        )
        if latest is None or int(latest["id"]) != move_id:
            raise ConflictError("only the latest recorded move may be voided")
        return store.transition("go_moves", move_id, "void")
