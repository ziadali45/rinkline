"""Registration for the volleyball club.

Courts, teams, and players are added here; match
lifecycle and set recording live in
``volleyball_club_reports`` and are re-exported so
existing imports keep working.
"""

from __future__ import annotations

from rinkline.store import Record, Store
from rinkline.store_spec import require_choice
from rinkline.volleyball_club_domain import DIVISIONS, NET_HEIGHT_MM, POSITIONS
from rinkline.volleyball_club_reports import cancel_volleyball_match as cancel_volleyball_match
from rinkline.volleyball_club_reports import court_position as court_position
from rinkline.volleyball_club_reports import record_set as record_set
from rinkline.volleyball_club_reports import record_substitution as record_substitution
from rinkline.volleyball_club_reports import schedule_match as schedule_match
from rinkline.volleyball_club_reports import start_match as start_match
from rinkline.volleyball_club_reports import team_position as team_position
from rinkline.volleyball_club_reports import volleyball_summary as volleyball_summary


def add_court(store: Store, code: str, name: str, division: str) -> Record:
    """Register a court; the net stands at the division height."""
    require_choice("division", division, DIVISIONS)
    return store.add(
        "vb_courts", code=code, name=name, division=division, net_height_mm=NET_HEIGHT_MM[division]
    )


def add_team(store: Store, code: str, name: str, division: str) -> Record:
    """Register a team in its division."""
    require_choice("division", division, DIVISIONS)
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
    require_choice("position", position, POSITIONS)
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
