"""Service layer for volleyball_club: transactional domain logic.

Sets, nets, substitutions, and specs live in
``volleyball_club_domain``; this module keeps courts, teams,
players, matches, sets, and substitutions, closing a match in
the transaction that records its third set.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.volleyball_club_domain import (
    DIVISIONS,
    MATCH_STATUSES,
    MEMBER_KINDS,
    MIN_SQUAD,
    NET_HEIGHT_MM,
    POSITIONS,
    SETS_TO_WIN,
    SUBSTITUTION_CAP,
    cancellation_refund_cents,
    match_fee_cents,
    points_ratio_bp,
    sets_ratio_bp,
    valid_final_set,
)


def add_court(store: Store, code: str, name: str, division: str) -> Record:
    """Register a court; the net stands at the division height."""
    if division not in DIVISIONS:
        raise ValidationError(f"division must be one of {', '.join(DIVISIONS)}")
    return store.add(
        "vb_courts", code=code, name=name, division=division, net_height_mm=NET_HEIGHT_MM[division]
    )


def add_team(store: Store, code: str, name: str, division: str) -> Record:
    """Register a team in its division."""
    if division not in DIVISIONS:
        raise ValidationError(f"division must be one of {', '.join(DIVISIONS)}")
    return store.add("vb_teams", code=code, name=name, division=division)


def add_player(
    store: Store,
    code: str,
    name: str,
    email: str,
    team_id: int,
    position: str,
    shirt_number: int,
    is_captain: int,
) -> Record:
    """Register a player; the libero flag follows the position."""
    if position not in POSITIONS:
        raise ValidationError(f"position must be one of {', '.join(POSITIONS)}")
    with store.transaction():
        store.get("vb_teams", team_id)
        return store.add(
            "vb_players",
            code=code,
            name=name,
            email=email,
            team_id=team_id,
            position=position,
            shirt_number=shirt_number,
            is_libero=1 if position == "libero" else 0,
            is_captain=is_captain,
        )


def schedule_match(
    store: Store,
    court_id: int,
    team_one_id: int,
    team_two_id: int,
    member_kind: str,
    starts_at: str,
) -> Record:
    """Schedule a match; both teams must field a full squad."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        court = store.get("vb_courts", court_id)
        for team_id in (team_one_id, team_two_id):
            squad = store.count("vb_players", {"team_id": team_id, "status": "active"})
            if squad < MIN_SQUAD:
                raise ConflictError(
                    f"team #{team_id} has {squad} active players, a side needs {MIN_SQUAD}"
                )
        return store.add(
            "vb_matches",
            court_id=court_id,
            team_one_id=team_one_id,
            team_two_id=team_two_id,
            member_kind=member_kind,
            starts_at=starts_at,
            fee_cents=match_fee_cents(str(court["division"]), member_kind),
        )


def start_match(store: Store, match_id: int) -> Record:
    """Move a scheduled match onto the court."""
    with store.transaction():
        match = store.get("vb_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("vb_matches", match_id, "playing")


def record_set(
    store: Store,
    match_id: int,
    points_one: int,
    points_two: int,
    minutes_played: int,
    played_at: str,
) -> Record:
    """Record a finished set; the third set closes the match.

    The set number is the next in sequence, so the decider is
    scored to fifteen by construction, and a score a set could
    never end on is refused before anything is written.
    """
    parse_ts(played_at, "played_at")
    with store.transaction():
        match = store.get("vb_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        played = store.count("vb_sets", {"match_id": match_id, "status": "recorded"})
        number = played + 1
        if not valid_final_set(number, points_one, points_two):
            raise ValidationError(f"{points_one}-{points_two} is not a finished set {number} score")
        winner_id = int(match["team_one_id"] if points_one > points_two else match["team_two_id"])
        row = store.add(
            "vb_sets",
            match_id=match_id,
            set_number=number,
            minutes_played=minutes_played,
            points_one=points_one,
            points_two=points_two,
            winner_id=winner_id,
            played_at=played_at,
        )
        sets_one = int(match["sets_one"]) + (1 if points_one > points_two else 0)
        sets_two = int(match["sets_two"]) + (1 if points_two > points_one else 0)
        closed = max(sets_one, sets_two) >= SETS_TO_WIN
        if closed:
            store.transition(
                "vb_matches",
                match_id,
                "finished",
                {"sets_one": sets_one, "sets_two": sets_two, "winner_id": winner_id},
            )
        else:
            store.patch("vb_matches", match_id, sets_one=sets_one, sets_two=sets_two)
    row["sets_one"] = sets_one
    row["sets_two"] = sets_two
    row["match_winner_id"] = winner_id if closed else 0
    return row


def record_substitution(
    store: Store,
    match_id: int,
    team_id: int,
    set_number: int,
    player_off_id: int,
    player_on_id: int,
    score_one: int,
    score_two: int,
    made_at: str,
) -> Record:
    """Record a substitution inside the set cap.

    Whether the change is a free libero swap is read off the
    players themselves — either side wearing the libero jersey
    makes it free — never asserted by the caller.
    """
    parse_ts(made_at, "made_at")
    with store.transaction():
        off = store.get("vb_players", player_off_id)
        on = store.get("vb_players", player_on_id)
        libero_swap = 1 if int(off["is_libero"]) or int(on["is_libero"]) else 0
        row = store.add(
            "vb_substitutions",
            match_id=match_id,
            team_id=team_id,
            set_number=set_number,
            player_off_id=player_off_id,
            player_on_id=player_on_id,
            libero_swap=libero_swap,
            score_one=score_one,
            score_two=score_two,
            made_at=made_at,
        )
        used = store.count(
            "vb_substitutions",
            {
                "match_id": match_id,
                "team_id": team_id,
                "set_number": set_number,
                "libero_swap": 0,
                "status": "recorded",
            },
        )
    row["substitutions_used"] = used
    row["substitutions_left"] = SUBSTITUTION_CAP - used
    return row


def cancel_volleyball_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel a volleyball match for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("vb_matches", match_id)
        if match["status"] not in ("scheduled", "playing"):
            raise ConflictError(f"match #{match_id} already {match['status']}")
        refund = cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("vb_matches", match_id, "cancelled", {"refund_cents": refund})


def team_position(store: Store, team_id: int) -> Record:
    """One team's matches, sets, points, and ratios, in SQL."""
    team = store.get("vb_teams", team_id)
    as_one = tuple(
        int(row["id"]) for row in store.list("vb_matches", where={"team_one_id": team_id})
    )
    as_two = tuple(
        int(row["id"]) for row in store.list("vb_matches", where={"team_two_id": team_id})
    )
    points_won = (
        store.sum_field("vb_sets", "points_one", {"match_id": as_one, "status": "recorded"})
        if as_one
        else 0
    ) + (
        store.sum_field("vb_sets", "points_two", {"match_id": as_two, "status": "recorded"})
        if as_two
        else 0
    )
    points_lost = (
        store.sum_field("vb_sets", "points_two", {"match_id": as_one, "status": "recorded"})
        if as_one
        else 0
    ) + (
        store.sum_field("vb_sets", "points_one", {"match_id": as_two, "status": "recorded"})
        if as_two
        else 0
    )
    sets_won = store.count("vb_sets", {"winner_id": team_id, "status": "recorded"})
    sets_played = (
        store.count("vb_sets", {"match_id": as_one, "status": "recorded"}) if as_one else 0
    ) + (store.count("vb_sets", {"match_id": as_two, "status": "recorded"}) if as_two else 0)
    return {
        "team": team,
        "squad": store.count("vb_players", {"team_id": team_id, "status": "active"}),
        "matches_finished": store.count(
            "vb_matches", {"team_one_id": team_id, "status": "finished"}
        )
        + store.count("vb_matches", {"team_two_id": team_id, "status": "finished"}),
        "wins": store.count("vb_matches", {"winner_id": team_id, "status": "finished"}),
        "sets_won": sets_won,
        "sets_lost": sets_played - sets_won,
        "sets_ratio_bp": sets_ratio_bp(sets_won, sets_played - sets_won),
        "points_won": points_won,
        "points_lost": points_lost,
        "points_ratio_bp": points_ratio_bp(points_won, points_lost),
        "substitutions": store.count(
            "vb_substitutions", {"team_id": team_id, "libero_swap": 0, "status": "recorded"}
        ),
    }


def court_position(store: Store, court_id: int) -> Record:
    """One court's matches, sets, and fees, counted in SQL."""
    court = store.get("vb_courts", court_id)
    match_ids = tuple(
        int(row["id"]) for row in store.list("vb_matches", where={"court_id": court_id})
    )
    return {
        "court": court,
        "matches_finished": store.count("vb_matches", {"court_id": court_id, "status": "finished"}),
        "matches_scheduled": store.count(
            "vb_matches", {"court_id": court_id, "status": "scheduled"}
        ),
        "sets": store.count("vb_sets", {"match_id": match_ids, "status": "recorded"})
        if match_ids
        else 0,
        "fees_cents": store.sum_field(
            "vb_matches",
            "fee_cents",
            {"court_id": court_id, "status": ("scheduled", "playing", "finished")},
        ),
    }


def volleyball_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courts, teams, matches, fees, and sets in a window."""
    window = store.window(start, end)
    return {
        "courts_in_service": store.count("vb_courts", {"status": "in_service"}),
        "courts_by_division": store.group_counts("vb_courts", "division", choices=DIVISIONS),
        "teams_by_division": store.group_counts("vb_teams", "division", choices=DIVISIONS),
        "players_by_position": store.group_counts("vb_players", "position", choices=POSITIONS),
        "matches": window.count("vb_matches", "starts_at"),
        "matches_by_status": store.group_counts("vb_matches", "status", choices=MATCH_STATUSES),
        "fees_cents": store.sum_field(
            "vb_matches", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "sets": window.count("vb_sets", "played_at"),
        "substitutions": window.count("vb_substitutions", "made_at", libero_swap=0),
        "libero_swaps": window.count("vb_substitutions", "made_at", libero_swap=1),
        "member_kinds": list(MEMBER_KINDS),
    }
