"""Press box: accreditation, seats, bibs, and the mixed zone.

Rules unique to this slice:
- Accreditation is per person, per outlet, per game, and it is a
  register of names: who was admitted to work, for whom, and with
  what access (press box, mixed zone, photo position, press
  conference). A person holds one live accreditation per game, so
  a borrowed pass shows up as a second name on one credential.
- Press seats are counted like any other seats: a game has a
  stated press-box capacity and accreditation past it is refused
  inside the transaction, however senior the outlet. Photo bibs
  are numbered kit: issued against an accreditation, returned by
  number, and a bib not returned is charged at its stated deposit
  in exact cents.
- Mixed-zone access runs in stated windows after the game: an
  accreditation with mixed-zone access names its window, and a
  window that ends before it starts, or runs past ninety minutes,
  is refused, because the corridor is a workplace with a clock.
- No-shows are recorded, not remembered: an accreditation not
  collected by puck drop is marked, and an outlet with three
  no-shows in the register is flagged in the summary before the
  next allocation round.
- The catalogue is viewer-safe. Accreditation, seats, bibs, and
  the summary need a manager; bib issue and return need an
  operator at the desk.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

ACCESS_KINDS = ("press_box", "mixed_zone", "photo_position", "press_conference")
BIB_DEPOSIT_CENTS = 2_500
MIXED_ZONE_MAX_MINUTES = 90
NO_SHOW_FLAG_COUNT = 3


def mixed_zone_minutes(starts_at: str, ends_at: str) -> int:
    """Exact mixed-zone window in minutes, bounded at ninety."""
    minutes = int(
        (parse_ts(ends_at, "ends_at") - parse_ts(starts_at, "starts_at")).total_seconds() // 60
    )
    if minutes <= 0:
        raise ValidationError("mixed-zone window must end after it starts")
    if minutes > MIXED_ZONE_MAX_MINUTES:
        raise ValidationError(
            f"mixed-zone window runs {minutes} minutes; the limit is {MIXED_ZONE_MAX_MINUTES}"
        )
    return minutes


def _validate_accreditation(_store: Store, values: Record) -> None:
    if values["access"] == "mixed_zone":
        if not values.get("window_starts_at") or not values.get("window_ends_at"):
            raise ValidationError("mixed-zone access must name its window")
        mixed_zone_minutes(str(values["window_starts_at"]), str(values["window_ends_at"]))


GAME_SPEC = spec(
    "press_games",
    game_label=text(max_length=80),
    starts_at=stamp(),
    press_capacity=count(minimum=1, maximum=500),
    status=status("open", ("open", "closed", "cancelled")),
    unique=("game_label",),
    transitions={"open": ("closed", "cancelled")},
)

ACCREDITATION_SPEC = spec(
    "press_accreditations",
    game_id=ref(),
    person_name=text(max_length=80),
    outlet=text(max_length=80),
    access=text(choices=ACCESS_KINDS),
    window_starts_at=stamp(required=False),
    window_ends_at=stamp(required=False),
    status=status("granted", ("granted", "collected", "no_show", "revoked")),
    transitions={"granted": ("collected", "no_show", "revoked"), "collected": ("revoked",)},
    validate=_validate_accreditation,
)

BIB_SPEC = spec(
    "photo_bibs",
    bib_number=count(minimum=1, maximum=999),
    status=status("in_stock", ("in_stock", "issued", "lost", "retired")),
    unique=("bib_number",),
    transitions={"in_stock": ("issued", "retired"), "issued": ("in_stock", "lost")},
)

BIB_ISSUE_SPEC = spec(
    "bib_issues",
    bib_id=ref(),
    accreditation_id=ref(),
    issued_at=stamp(),
    returned_at=stamp(required=False),
    deposit_cents=money(default=BIB_DEPOSIT_CENTS),
    charged_cents=money(default=0),
    status=status("out", ("out", "returned", "charged")),
    transitions={"out": ("returned", "charged")},
)

SPECS = {s.table: s for s in (GAME_SPEC, ACCREDITATION_SPEC, BIB_SPEC, BIB_ISSUE_SPEC)}


# -- service layer ---------------------------------------------------
def accredit(
    store: Store,
    game_id: int,
    person_name: str,
    outlet: str,
    access: str,
    window_starts_at: str | None,
    window_ends_at: str | None,
) -> Record:
    """Accredit one person for one game inside press capacity."""
    if access not in ACCESS_KINDS:
        raise ValidationError(f"access must be one of {ACCESS_KINDS}: {access!r}")
    with store.transaction():
        game = store.get("press_games", game_id)
        if game["status"] != "open":
            raise ConflictError(f"game {game['game_label']} is {game['status']}")
        live = [
            row
            for row in store.list("press_accreditations", where={"game_id": game_id})
            if row["status"] in ("granted", "collected")
        ]
        if any(row["person_name"] == person_name for row in live):
            raise ConflictError(f"{person_name} already holds accreditation for this game")
        seated = sum(1 for row in live if row["access"] == "press_box")
        if access == "press_box" and seated >= int(game["press_capacity"]):
            raise ConflictError(
                f"press box holds {game['press_capacity']} and is full for {game['game_label']}"
            )
        values: Record = {
            "game_id": game_id,
            "person_name": person_name,
            "outlet": outlet,
            "access": access,
        }
        if window_starts_at:
            values["window_starts_at"] = window_starts_at
        if window_ends_at:
            values["window_ends_at"] = window_ends_at
        entry = store.create("press_accreditations", values)
    entry["press_seats_left"] = int(game["press_capacity"]) - seated - (access == "press_box")
    return entry


def collect(store: Store, accreditation_id: int, collected_at: str) -> Record:
    """Mark an accreditation collected at the desk, explicit time."""
    parse_ts(collected_at, "collected_at")
    row = store.get("press_accreditations", accreditation_id)
    if row["status"] != "granted":
        raise ConflictError(f"accreditation #{accreditation_id} is {row['status']}")
    entry = store.transition("press_accreditations", accreditation_id, "collected")
    entry["collected_at"] = collected_at
    return entry


def mark_no_shows(store: Store, game_id: int, at: datetime) -> list[Record]:
    """Mark uncollected accreditations no-show at an explicit time."""
    game = store.get("press_games", game_id)
    if at < parse_ts(str(game["starts_at"])):
        raise ValidationError("no-shows are marked at or after puck drop")
    marked: list[Record] = []
    with store.transaction():
        for row in store.list(
            "press_accreditations", where={"game_id": game_id, "status": "granted"}
        ):
            marked.append(store.transition("press_accreditations", int(row["id"]), "no_show"))
    return marked


def issue_bib(store: Store, bib_id: int, accreditation_id: int, issued_at: str) -> Record:
    """Issue a numbered bib against a collected accreditation."""
    parse_ts(issued_at, "issued_at")
    with store.transaction():
        bib = store.get("photo_bibs", bib_id)
        if bib["status"] != "in_stock":
            raise ConflictError(f"bib {bib['bib_number']} is {bib['status']}")
        accreditation = store.get("press_accreditations", accreditation_id)
        if accreditation["status"] != "collected":
            raise ConflictError(
                f"accreditation #{accreditation_id} is {accreditation['status']}, not collected"
            )
        if accreditation["access"] != "photo_position":
            raise ValidationError("bibs go to photo-position accreditation only")
        entry = store.create(
            "bib_issues",
            {"bib_id": bib_id, "accreditation_id": accreditation_id, "issued_at": issued_at},
        )
        store.transition("photo_bibs", bib_id, "issued")
    entry["bib_number"] = bib["bib_number"]
    return entry


def return_bib(store: Store, issue_id: int, returned_at: str) -> Record:
    """Return a bib by its issue; the bib goes back into stock."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get("bib_issues", issue_id)
        if issue["status"] != "out":
            raise ConflictError(f"bib issue #{issue_id} is {issue['status']}")
        entry = store.transition("bib_issues", issue_id, "returned", {"returned_at": returned_at})
        store.transition("photo_bibs", int(issue["bib_id"]), "in_stock")
    entry["charged_cents"] = 0
    return entry


def charge_bib(store: Store, issue_id: int, charged_at: str) -> Record:
    """Charge the deposit for a bib not returned, exact cents."""
    parse_ts(charged_at, "charged_at")
    with store.transaction():
        issue = store.get("bib_issues", issue_id)
        if issue["status"] != "out":
            raise ConflictError(f"bib issue #{issue_id} is {issue['status']}")
        entry = store.transition(
            "bib_issues",
            issue_id,
            "charged",
            {"returned_at": charged_at, "charged_cents": issue["deposit_cents"]},
        )
        store.transition("photo_bibs", int(issue["bib_id"]), "lost")
    return entry


def press_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Accreditations, no-shows by outlet, bibs, and charges."""
    no_shows = store.list("press_accreditations", where={"status": "no_show"})
    by_outlet: dict[str, int] = {}
    for row in no_shows:
        by_outlet[str(row["outlet"])] = by_outlet.get(str(row["outlet"]), 0) + 1
    return {
        "games": store.count_between("press_games", "starts_at", start, end),
        "accreditations": store.count("press_accreditations"),
        "by_access": store.group_counts("press_accreditations", "access", choices=ACCESS_KINDS),
        "collected": store.count("press_accreditations", {"status": "collected"}),
        "no_shows": len(no_shows),
        "outlets_flagged": sorted(
            outlet for outlet, total in by_outlet.items() if total >= NO_SHOW_FLAG_COUNT
        ),
        "bibs_out": store.count("bib_issues", {"status": "out"}),
        "bib_charges_cents": store.sum_between(
            "bib_issues", "charged_cents", "issued_at", start, end
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    access_kinds=ACCESS_KINDS,
    bib_deposit_cents=BIB_DEPOSIT_CENTS,
    mixed_zone_max_minutes=MIXED_ZONE_MAX_MINUTES,
    no_show_flag_count=NO_SHOW_FLAG_COUNT,
)
add_game = commands.creator("press_games", ("game_label", "starts_at", "press_capacity"))
list_games = commands.lister("press_games", order="starts_at", filters=("status",))
list_accreditations = commands.lister(
    "press_accreditations", order="person_name", filters=("access", "status", "outlet")
)
add_bib = commands.creator("photo_bibs", ("bib_number",))
list_bibs = commands.lister("photo_bibs", order="bib_number", filters=("status",))
accredit_cmd = commands.delegate(
    accredit,
    "game_id:int",
    "person_name",
    "outlet",
    "access",
    "window_starts_at:datestr?",
    "window_ends_at:datestr?",
)
collect_cmd = commands.delegate(collect, "id:int", "collected_at")
no_shows = commands.delegate(mark_no_shows, "game_id:int", "at:date")
bib_issue = commands.delegate(issue_bib, "bib_id:int", "accreditation_id:int", "issued_at")
bib_return = commands.delegate(return_bib, "id:int", "returned_at")
bib_charge = commands.delegate(charge_bib, "id:int", "charged_at")
summary = commands.delegate(press_summary, "window")

COMMANDS = commands.registry(
    "pressbox",
    ("catalogue", "Access kinds and bib deposit.", catalogue),
    ("game-add", "Open press accreditation for a game (manager).", add_game),
    ("games", "Press games (manager).", list_games),
    ("accredit", "Accredit a person (manager).", accredit_cmd),
    ("accreditations", "Accreditation register (manager).", list_accreditations),
    ("collect", "Collect accreditation (manager).", collect_cmd),
    ("no-shows", "Mark no-shows at puck drop (manager).", no_shows),
    ("bib-add", "Add a photo bib (manager).", add_bib),
    ("bibs", "Photo bibs (manager).", list_bibs),
    ("bib-issue", "Issue a bib at the desk.", bib_issue),
    ("bib-return", "Return a bib at the desk.", bib_return),
    ("bib-charge", "Charge a lost bib deposit (manager).", bib_charge),
    ("summary", "Press box summary (manager).", summary),
)
