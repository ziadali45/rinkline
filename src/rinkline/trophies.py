"""Trophies and honours: engraving, custody, and insurance.

Rules unique to this slice:
- Engraving is priced per character in exact cents, spaces free:
  "J. Smith 2027" is twelve priced characters. The engraved text
  is stored exactly as cut, so next year's engraver matches the
  lettering instead of guessing.
- A trophy leaves the cabinet only on a custody record naming
  who holds it and the return date; a trophy already out cannot
  be lent again, and an overdue return is named in the summary.
- Insurance value is stated in cents and reviewed yearly; a
  trophy whose valuation is over a year old is flagged, because
  silver does not hold still.
- Winners are recorded per season with the competition named; the
  same trophy cannot have two winners in one season.
- Valuations and custody names are manager-only; the honours
  list itself is public, as honours should be.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

ENGRAVING_CENTS_PER_CHAR = 45
VALUATION_VALID_DAYS = 365
MAX_CUSTODY_DAYS = 90
MATERIALS = ("silver", "silver_plate", "pewter", "glass", "wood", "other")


def engraving_cents(text_value: str) -> int:
    priced = sum(1 for char in text_value if not char.isspace())
    if priced < 1:
        raise ValidationError("engraving text must contain a priced character")
    return priced * ENGRAVING_CENTS_PER_CHAR


def _trophy(store: Store, trophy_id: int) -> Record:
    return store.get("trophies", trophy_id)


def _validate_trophy(_store: Store, values: Record) -> None:
    if int(values["insurance_value_cents"]) < 1:
        raise ValidationError("insurance_value_cents must be at least 1")


def _validate_winner(store: Store, values: Record) -> None:
    trophy = _trophy(store, int(values["trophy_id"]))
    if trophy["status"] == "retired":
        raise ConflictError(f"trophy #{trophy['id']} is retired")
    values["engraving_cents"] = engraving_cents(str(values["engraved_text"]))
    if creating(values):
        for row in store.list(
            "trophy_winners", where={"trophy_id": trophy["id"], "season": values["season"]}
        ):
            if row["status"] == "recorded":
                raise ConflictError(f"{trophy['name']} already has a {values['season']} winner")


def _validate_custody(store: Store, values: Record) -> None:
    if not creating(values):
        return
    trophy = _trophy(store, int(values["trophy_id"]))
    if trophy["status"] != "in_cabinet":
        raise ConflictError(f"trophy #{trophy['id']} is {trophy['status']}, not in cabinet")
    taken = parse_ts(str(values["taken_at"]), "taken_at")
    due = parse_ts(str(values["return_due_at"]), "return_due_at")
    if due <= taken:
        raise ValidationError("return_due_at must be after taken_at")
    if due - taken > timedelta(days=MAX_CUSTODY_DAYS):
        raise ValidationError(f"custody runs at most {MAX_CUSTODY_DAYS} days")


TROPHY_SPEC = spec(
    "trophies",
    name=text(max_length=80),
    competition=text(max_length=80),
    material=text(choices=MATERIALS),
    insurance_value_cents=money(),
    valued_at=stamp(),
    cabinet_position=text(max_length=40),
    status=status("in_cabinet", ("in_cabinet", "on_loan", "retired")),
    transitions={
        "in_cabinet": ("on_loan", "retired"),
        "on_loan": ("in_cabinet",),
    },
    validate=_validate_trophy,
)

WINNER_SPEC = spec(
    "trophy_winners",
    trophy_id=ref(),
    season=text(max_length=20),
    winner_name=text(),
    engraved_text=text(max_length=120),
    engraving_cents=money(default=0),
    won_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_winner,
)

CUSTODY_SPEC = spec(
    "trophy_custody",
    trophy_id=ref(),
    holder_name=text(),
    taken_at=stamp(),
    return_due_at=stamp(),
    returned_at=stamp(required=False),
    condition_out=text(choices=("excellent", "good", "marked")),
    condition_in=text(choices=("excellent", "good", "marked"), required=False),
    status=status("out", ("out", "returned")),
    transitions={"out": ("returned",)},
    validate=_validate_custody,
)

SPECS = {s.table: s for s in (TROPHY_SPEC, WINNER_SPEC, CUSTODY_SPEC)}


# -- service layer ---------------------------------------------------
def lend_trophy(
    store: Store,
    trophy_id: int,
    holder_name: str,
    taken_at: str,
    return_due_at: str,
    condition_out: str,
) -> Record:
    """Lend a trophy; custody and cabinet state move together."""
    parse_ts(taken_at, "taken_at")
    parse_ts(return_due_at, "return_due_at")
    with store.transaction():
        row = store.create(
            "trophy_custody",
            {
                "trophy_id": trophy_id,
                "holder_name": holder_name,
                "taken_at": taken_at,
                "return_due_at": return_due_at,
                "condition_out": condition_out,
            },
        )
        store.transition("trophies", trophy_id, "on_loan")
    return row


def return_trophy(store: Store, custody_id: int, returned_at: str, condition_in: str) -> Record:
    """Return a trophy; lateness and condition change are shown."""
    moment = parse_ts(returned_at, "returned_at")
    custody = store.get("trophy_custody", custody_id)
    if moment < parse_ts(str(custody["taken_at"])):
        raise ValidationError("returned_at cannot precede taken_at")
    with store.transaction():
        updated = store.transition(
            "trophy_custody",
            custody_id,
            "returned",
            {"returned_at": returned_at, "condition_in": condition_in},
        )
        store.transition("trophies", int(custody["trophy_id"]), "in_cabinet")
    updated["days_late"] = max(0, (moment - parse_ts(str(custody["return_due_at"]))).days)
    updated["condition_changed"] = condition_in != custody["condition_out"]
    return updated


def honours_list(store: Store, season: str) -> list[Record]:
    """Public honours for a season: trophy, competition, winner."""
    rows = []
    for winner in store.list(
        "trophy_winners",
        where={"season": season, "status": "recorded"},
        order="won_at",
    ):
        trophy = _trophy(store, int(winner["trophy_id"]))
        rows.append(
            {
                "trophy": trophy["name"],
                "competition": trophy["competition"],
                "winner_name": winner["winner_name"],
                "engraved_text": winner["engraved_text"],
                "season": season,
            }
        )
    return rows


def trophies_summary(store: Store, at: datetime) -> Record:
    """Cabinet, loans, overdue returns, stale valuations (manager)."""
    trophies = store.list("trophies")
    custody = store.list("trophy_custody", where={"status": "out"})
    overdue = [row for row in custody if parse_ts(str(row["return_due_at"])) < at]
    stale = [
        row
        for row in trophies
        if row["status"] != "retired"
        and at > parse_ts(str(row["valued_at"])) + timedelta(days=VALUATION_VALID_DAYS)
    ]
    return {
        "trophies": len(trophies),
        "in_cabinet": commands.count_where(trophies, "status", "in_cabinet"),
        "on_loan": commands.count_where(trophies, "status", "on_loan"),
        "overdue_returns": len(overdue),
        "stale_valuations": len(stale),
        "insured_value_cents": commands.total_cents(trophies, "insurance_value_cents"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    materials=MATERIALS,
    engraving_cents_per_char=ENGRAVING_CENTS_PER_CHAR,
    valuation_valid_days=VALUATION_VALID_DAYS,
    max_custody_days=MAX_CUSTODY_DAYS,
)
list_trophies = commands.lister(
    "trophies", order="name", filters=("status", "material", "competition")
)
add_trophy = commands.creator(
    "trophies",
    (
        "name",
        "competition",
        "material",
        "insurance_value_cents",
        "valued_at",
        "cabinet_position",
    ),
)
record_winner = commands.creator(
    "trophy_winners",
    ("trophy_id", "season", "winner_name", "engraved_text", "won_at"),
)
list_winners = commands.lister(
    "trophy_winners", order="won_at", filters=("season",), int_filters=("trophy_id",)
)
list_custody = commands.lister(
    "trophy_custody", order="taken_at", filters=("status",), int_filters=("trophy_id",)
)


@commands.options("engraved_text")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    text_value = commands.require(args, "engraved_text")
    return {
        "engraved_text": text_value,
        "priced_characters": sum(1 for char in text_value if not char.isspace()),
        "engraving_cents": engraving_cents(text_value),
    }


@commands.options("season")
def honours(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Public honours list for a season."""
    return honours_list(ctx.store, commands.require(args, "season"))


@commands.options("trophy_id", "holder_name", "taken_at", "return_due_at", "condition_out")
def lend(ctx: commands.Context, args: commands.Args) -> Record:
    """Lend a trophy on a custody record (manager)."""
    return lend_trophy(
        ctx.store,
        commands.require_int(args, "trophy_id"),
        commands.require(args, "holder_name"),
        commands.require(args, "taken_at"),
        commands.require(args, "return_due_at"),
        commands.require(args, "condition_out"),
    )


@commands.options("custody_id", "returned_at", "condition_in")
def return_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """Return a trophy to the cabinet (manager)."""
    return return_trophy(
        ctx.store,
        commands.require_int(args, "custody_id"),
        commands.require(args, "returned_at"),
        commands.require(args, "condition_in"),
    )


@commands.options("at")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Trophy cabinet summary at a date (manager)."""
    return trophies_summary(ctx.store, commands.require_date(args, "at"))


COMMANDS = commands.registry(
    "trophies",
    ("catalogue", "Materials, engraving price, custody limit.", catalogue),
    ("quote", "Engraving price for a text.", quote),
    ("honours", "Public honours list for a season.", honours),
    ("list", "Trophy register (manager).", list_trophies),
    ("add", "Register a trophy (manager).", add_trophy),
    ("winner-add", "Record a winner and engraving (manager).", record_winner),
    ("winners", "Winner register (manager).", list_winners),
    ("lend", "Lend a trophy (manager).", lend),
    ("custody", "Custody register (manager).", list_custody),
    ("return", "Return a trophy (manager).", return_cmd),
    ("summary", "Cabinet summary at a date (manager).", summary),
)
