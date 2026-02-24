"""Ice fishing: thickness-gated derbies, drilled holes, weigh-ins.

Rules unique to this slice:
- Ice thickness in millimetres gates the derby: under the
  lone-angler line no derby is planned, a drilled field wants
  more, and a crowd of fifty wants the thickest line, checked
  again as each entry joins the field.
- Drilled holes cap the field, counted in SQL inside the entry
  transaction; an angler checks in only at a hole they hold,
  and catches land only inside the derby window.
- Species carry bag limits and minimum lengths; a heavy catch
  names its verifier, points derive from whole grams plus
  length, and the board sums each angler's heaviest verified
  fish in SQL before splitting the pot exactly.
- Angler and verifier names make the registers manager-only;
  drilling, entries, and the weigh-in are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.ice_fishing_domain import (
    CATCH_SPEC,
    CATEGORIES,
    DERBY_SPEC,
    ENTRY_SPEC,
    HOLE_SPEC,
    SPECIES,
    SPECS,
    ZONES,
    bag_room,
    catch_points,
    entry_fee_cents,
    hole_spacing_ok,
    ice_verdict,
    needs_verifier,
    prize_split_cents,
    quote_ice_fishing,
    verified_share_bp,
)
from rinkline.ice_fishing_services import (
    add_derby,
    assign_hole,
    check_in,
    close_derby,
    derby_position,
    drill_hole,
    enter_derby,
    hole_map,
    leaderboard,
    record_catch,
    verify_catch,
)
from rinkline.store import Record, Store

__all__ = [
    "CATCH_SPEC",
    "CATEGORIES",
    "COMMANDS",
    "DERBY_SPEC",
    "ENTRY_SPEC",
    "HOLE_SPEC",
    "SPECIES",
    "SPECS",
    "ZONES",
    "add_derby",
    "assign_hole",
    "bag_room",
    "catch_points",
    "check_in",
    "close_derby",
    "derby_position",
    "drill_hole",
    "enter_derby",
    "entry_fee_cents",
    "hole_map",
    "hole_spacing_ok",
    "ice_fishing_summary",
    "ice_verdict",
    "leaderboard",
    "needs_verifier",
    "prize_split_cents",
    "quote_ice_fishing",
    "record_catch",
    "verified_share_bp",
    "verify_catch",
]


def ice_fishing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Derbies, entries, fees, and species in an explicit window."""
    window = store.window(start, end)
    return {
        "derbies": window.count("ice_fishing_derbies", "starts_at"),
        "entries": store.count("ice_fishing_entries", {"status": "checked_in"}),
        "fees_cents": store.sum_field(
            "ice_fishing_entries",
            "fee_cents",
            {"status": ("entered", "checked_in")},
        ),
        "catches_by_species": window.groups("ice_fishing_catches", "species", SPECIES, "caught_at"),
        "verified_grams": window.total(
            "ice_fishing_catches", "weight_grams", "caught_at", status="verified"
        ),
        "unverified_catches": store.count("ice_fishing_catches", {"status": "recorded"}),
    }


catalogue = commands.catalogue_of(categories=CATEGORIES, species=SPECIES, zones=ZONES)
list_derbies = commands.lister("ice_fishing_derbies", order="starts_at", filters=("status",))
list_entries = commands.lister(
    "ice_fishing_entries", filters=("category", "status"), int_filters=("derby_id",)
)
list_catches = commands.lister(
    "ice_fishing_catches",
    order="caught_at",
    filters=("species", "status"),
    int_filters=("entry_id",),
)
derby_add = commands.delegate(
    add_derby, "code", "name", "starts_at", "ends_at", "ice_thickness_mm:int"
)
derby_open = commands.transitioner("ice_fishing_derbies", "open")
derby_cancel = commands.transitioner("ice_fishing_derbies", "cancelled")
derby_close = commands.delegate(close_derby, "id:int", "closed_at")
hole_drill = commands.delegate(drill_hole, "derby_id:int", "hole_number:int", "zone")
hole_close = commands.transitioner("ice_fishing_holes", "closed")
enter = commands.delegate(enter_derby, "derby_id:int", "angler_name", "category")
assign = commands.delegate(assign_hole, "id:int", "hole_id:int")
checkin = commands.delegate(check_in, "id:int", "checked_at")
withdraw = commands.transitioner("ice_fishing_entries", "withdrawn")
weigh = commands.delegate(
    record_catch,
    "entry_id:int",
    "species",
    "weight_grams:int",
    "length_mm:int",
    "caught_at",
    "verifier_name?",
)
verify = commands.delegate(verify_catch, "id:int")
reject = commands.transitioner("ice_fishing_catches", "rejected")
board = commands.delegate(leaderboard, "id:int")
position = commands.delegate(derby_position, "id:int")
quote = commands.calculator(quote_ice_fishing, "adults:int", "juniors:int", "families:int")
holes = commands.delegate(hole_map, "id:int")
summary = commands.delegate(ice_fishing_summary, "window")

COMMANDS = commands.registry(
    "icefishing",
    ("catalogue", "Categories, species, and zones.", catalogue),
    ("quote", "Exact entry fees for a party.", quote),
    ("derbies", "Derbies with ice thickness (manager).", list_derbies),
    ("entries", "Entries with angler names (manager).", list_entries),
    ("catches", "Catches with verifier names (manager).", list_catches),
    ("board", "Leaderboard and prize split (manager).", board),
    ("position", "Derby standing and verified weight (manager).", position),
    ("hole-map", "Holes by zone and state (manager).", holes),
    ("summary", "Ice fishing summary (manager).", summary),
    ("derby-add", "Plan a derby on measured ice.", derby_add),
    ("derby-open", "Open a derby field.", derby_open),
    ("derby-cancel", "Cancel a derby.", derby_cancel),
    ("derby-close", "Close a derby, weigh-ins resolved.", derby_close),
    ("hole-drill", "Drill a numbered hole.", hole_drill),
    ("hole-close", "Close a hole.", hole_close),
    ("enter", "Enter an angler while holes remain.", enter),
    ("assign", "Seat an angler at an available hole.", assign),
    ("checkin", "Check an angler in at their hole.", checkin),
    ("withdraw", "Withdraw an entry.", withdraw),
    ("weigh", "Weigh a catch inside the window.", weigh),
    ("verify", "Verify a recorded catch.", verify),
    ("reject", "Reject a recorded catch.", reject),
)
