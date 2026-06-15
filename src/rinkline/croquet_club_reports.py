"""Match-day services and reports for the croquet club.

Turn recording, bisque handling, hoop positions, and the
summary live here; registering lawns, players, and mallets
stays in services, which re-exports these names. A bisque
is spent in the transaction that records the turn.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import croquet_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def _side(match: Record, player_id: int) -> str:
    return "one" if int(match["player_one_id"]) == player_id else "two"


def _playing_match(store: Store, match_id: int) -> Record:
    """The match row, refused unless play is under way."""
    match = store.get("croquet_matches", match_id)
    if match["status"] != "playing":
        raise ConflictError(f"match #{match_id} is {match['status']}")
    return match


def schedule_match(
    store: Store,
    lawn_id: int,
    player_one_id: int,
    player_two_id: int,
    member_kind: str,
    starts_at: str,
) -> Record:
    """Schedule a match; bisques follow the handicap gap."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        lawn = store.get("croquet_lawns", lawn_id)
        one = store.get("croquet_players", player_one_id)
        two = store.get("croquet_players", player_two_id)
        bisques = domain.bisques_for(int(one["handicap"]), int(two["handicap"]))
        return store.add(
            "croquet_matches",
            lawn_id=lawn_id,
            player_one_id=player_one_id,
            player_two_id=player_two_id,
            member_kind=member_kind,
            starts_at=starts_at,
            fee_cents=domain.match_fee_cents(str(lawn["surface"]), member_kind),
            bisques_one=bisques[0],
            bisques_two=bisques[1],
        )


def start_match(store: Store, match_id: int) -> Record:
    """Move a scheduled match onto the lawn."""
    with store.transaction():
        match = store.get("croquet_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("croquet_matches", match_id, "playing")


def finish_match(store: Store, match_id: int, golden_hoop_winner_id: int = 0) -> Record:
    """Close a match on peg-out, hoop count, or a golden hoop.

    Level hoops at time need the golden-hoop winner named; the
    index movement discounts bisques the loser actually spent.
    """
    with store.transaction():
        match = _playing_match(store, match_id)
        hoops_one, hoops_two = int(match["hoops_one"]), int(match["hoops_two"])
        if hoops_one == hoops_two:
            if golden_hoop_winner_id not in (
                int(match["player_one_id"]),
                int(match["player_two_id"]),
            ):
                raise ValidationError("level hoops need the golden-hoop winner named")
            winner_id = golden_hoop_winner_id
        else:
            winner_id = int(
                match["player_one_id"] if hoops_one > hoops_two else match["player_two_id"]
            )
            if golden_hoop_winner_id:
                raise ValidationError("a golden hoop is only for level hoops")
        loser_id = int(
            match["player_two_id"]
            if winner_id == int(match["player_one_id"])
            else match["player_one_id"]
        )
        loser_side = _side(match, loser_id)
        delta = domain.index_delta(
            True,
            int(match[f"bisques_{loser_side}"]),
            int(match[f"bisques_used_{loser_side}"]),
        )
        for player_id, move in ((winner_id, delta), (loser_id, -delta)):
            player = store.get("croquet_players", player_id)
            store.patch(
                "croquet_players",
                player_id,
                index_points=max(0, int(player["index_points"]) + move),
            )
        row = store.transition("croquet_matches", match_id, "finished", {"winner_id": winner_id})
    row["index_delta"] = delta
    row["pegged_out"] = 1 if max(hoops_one, hoops_two) >= domain.POINTS_TO_PEG_OUT else 0
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel a match for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("croquet_matches", match_id)
        if match["status"] not in ("scheduled", "playing"):
            raise ConflictError(f"match #{match_id} is {match['status']}")
        refund = domain.cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("croquet_matches", match_id, "cancelled", {"refund_cents": refund})


def _bisque_pending(store: Store, match_id: int, player_id: int, after_turn_id: int) -> bool:
    """A bisque taken after the last turn buys one extra turn.

    The take stamps the turn it followed; once the extra turn is
    recorded the previous turn moves on and the stamp no longer
    matches, so one bisque can never buy two turns.
    """
    return bool(
        store.count(
            "croquet_bisques",
            {
                "match_id": match_id,
                "player_id": player_id,
                "after_turn_id": after_turn_id,
                "status": "recorded",
            },
        )
    )


def take_bisque(store: Store, match_id: int, player_id: int, taken_at: str) -> Record:
    """Spend one bisque for an extra turn, counted live."""
    parse_ts(taken_at, "taken_at")
    with store.transaction():
        match = _playing_match(store, match_id)
        if player_id not in (int(match["player_one_id"]), int(match["player_two_id"])):
            raise ValidationError("that player is not in this match")
        side = _side(match, player_id)
        received = int(match[f"bisques_{side}"])
        used = int(match[f"bisques_used_{side}"])
        if used >= received:
            raise ConflictError("no bisques remain for that player")
        previous = store.latest("croquet_turns", where={"match_id": match_id, "status": "recorded"})
        row = store.add(
            "croquet_bisques",
            match_id=match_id,
            player_id=player_id,
            remaining_after=received - used - 1,
            after_turn_id=int(previous["id"]) if previous else 0,
            taken_at=taken_at,
        )
        store.patch("croquet_matches", match_id, **{f"bisques_used_{side}": used + 1})
    row["bisques_remaining"] = received - used - 1
    return row


def record_turn(
    store: Store,
    match_id: int,
    player_id: int,
    stroke_kind: str,
    succeeded: bool,
    played_at: str,
) -> Record:
    """Record one stroke, sequence and hoop order enforced.

    The previous recorded turn decides what may follow: a
    roquet obliges its croquet stroke from the same player, a
    croquet stroke its continuation, and a hoop that falls
    must be the hoop that player's ball runs for next.
    """
    parse_ts(played_at, "played_at")
    with store.transaction():
        match = _playing_match(store, match_id)
        previous = store.latest("croquet_turns", where={"match_id": match_id, "status": "recorded"})
        same_player = previous is not None and int(previous["player_id"]) == player_id
        allowed = domain.allowed_strokes(
            str(previous["stroke_kind"]) if previous else None, same_player
        )
        # A fresh turn may not be taken by the player who just
        # finished one, unless a bisque bought the extra turn.
        if (
            previous is not None
            and same_player
            and str(previous["stroke_kind"]) in ("miss", "continuation")
            and not _bisque_pending(store, match_id, player_id, int(previous["id"]))
        ):
            raise ConflictError("the turn passes to the other player")
        if stroke_kind not in allowed:
            raise ValidationError(
                f"after {previous['stroke_kind'] if previous else 'the start'} "
                f"the stroke must be one of {', '.join(allowed)}"
            )
        side = _side(match, player_id)
        banked = int(match[f"hoops_{side}"])
        label = domain.next_hoop(banked) if stroke_kind == "hoop" else ""
        points = 1 if stroke_kind == "hoop" and succeeded else 0
        row = store.add(
            "croquet_turns",
            match_id=match_id,
            player_id=player_id,
            stroke_kind=stroke_kind,
            hoop_label=label,
            succeeded=1 if succeeded else 0,
            points=points,
            played_at=played_at,
        )
        if points:
            store.patch("croquet_matches", match_id, **{f"hoops_{side}": banked + 1})
    row["hoops"] = banked + points
    row["next_hoop"] = (
        domain.next_hoop(banked + points)
        if banked + points < domain.POINTS_TO_PEG_OUT
        else "pegged out"
    )
    return row


def lawn_position(store: Store, lawn_id: int) -> Record:
    """One lawn's matches, hoops, and season wear, in SQL."""
    lawn = store.get("croquet_lawns", lawn_id)
    played = store.count("croquet_matches", {"lawn_id": lawn_id, "status": "finished"})
    return {
        "lawn": lawn,
        "matches_finished": played,
        "matches_scheduled": store.count(
            "croquet_matches", {"lawn_id": lawn_id, "status": "scheduled"}
        ),
        "hoops_scored": store.sum_field("croquet_matches", "hoops_one", {"lawn_id": lawn_id})
        + store.sum_field("croquet_matches", "hoops_two", {"lawn_id": lawn_id}),
        "fees_cents": store.sum_field(
            "croquet_matches",
            "fee_cents",
            {"lawn_id": lawn_id, "status": ("scheduled", "playing", "finished")},
        ),
        "wear_basis_points": domain.lawn_wear_bp(played, str(lawn["surface"])),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches, wins, hoops, and bisques, in SQL."""
    player = store.get("croquet_players", player_id)
    return {
        "player": player,
        "matches_finished": store.count(
            "croquet_matches", {"player_one_id": player_id, "status": "finished"}
        )
        + store.count("croquet_matches", {"player_two_id": player_id, "status": "finished"}),
        "wins": store.count("croquet_matches", {"winner_id": player_id, "status": "finished"}),
        "hoops": store.sum_field(
            "croquet_turns", "points", {"player_id": player_id, "status": "recorded"}
        ),
        "roquets": store.count(
            "croquet_turns",
            {"player_id": player_id, "stroke_kind": "roquet", "status": "recorded"},
        ),
        "bisques_taken": store.count(
            "croquet_bisques", {"player_id": player_id, "status": "recorded"}
        ),
    }


def croquet_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Lawns, matches, fees, and hoops in an explicit window."""
    window = store.window(start, end)
    return {
        "lawns_by_surface": store.group_counts("croquet_lawns", "surface", choices=domain.SURFACES),
        "players_by_status": store.group_counts(
            "croquet_players", "status", choices=domain.PLAYER_STATUSES
        ),
        "matches": window.count("croquet_matches", "starts_at"),
        "matches_by_status": store.group_counts(
            "croquet_matches", "status", choices=domain.MATCH_STATUSES
        ),
        "fees_cents": store.sum_field(
            "croquet_matches", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "hoops": window.count("croquet_turns", "played_at", stroke_kind="hoop", succeeded=1),
        "bisques_taken": window.count("croquet_bisques", "taken_at"),
        "member_kinds": list(domain.MEMBER_KINDS),
    }
