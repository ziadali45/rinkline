"""Pottery studio: kilns, firings, pieces, and glazes.

Rules unique to this slice:
- A cone peaks at a stated Celsius and a kiln refuses a cone
  past its rating; one kiln never fires two loads at once.
- Shelf space is claimed in square centimetres with clearance,
  counted live across the load, and the fee follows weight, cone,
  and firing kind exactly.
- Pieces move wet to bisque to glazed to fired; unloading a
  cooled firing advances every loaded piece once, with cracked
  pieces named by the operator and checked against the load.
- Maker names, emails, and fees are sensitive: registers,
  positions, and the summary need a manager. Loading, glazing,
  and unloading are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.pottery_studio_domain import (
    CLAYS,
    CONE_CELSIUS,
    FIRING_KINDS,
    FIRING_SPEC,
    GLAZE_SPEC,
    KILN_SPEC,
    PIECE_SPEC,
    SHRINKAGE_BP,
    SPECS,
    basis_points,
    cone_celsius,
    crack_basis_points,
    fired_size_mm,
    firing_fee_cents,
    glaze_grams_needed,
    grams_from_kg,
    piece_footprint_cm2,
    wet_size_mm,
)
from rinkline.pottery_studio_services import (
    complete_firing,
    firing_position,
    glaze_piece,
    kilns_due,
    load_piece,
    pottery_summary,
    quote_pottery,
    restock_glaze,
)

__all__ = [
    "CLAYS",
    "CONE_CELSIUS",
    "FIRING_KINDS",
    "FIRING_SPEC",
    "GLAZE_SPEC",
    "KILN_SPEC",
    "PIECE_SPEC",
    "SHRINKAGE_BP",
    "SPECS",
    "basis_points",
    "complete_firing",
    "cone_celsius",
    "crack_basis_points",
    "fired_size_mm",
    "firing_fee_cents",
    "firing_position",
    "glaze_grams_needed",
    "glaze_piece",
    "grams_from_kg",
    "kilns_due",
    "load_piece",
    "piece_footprint_cm2",
    "pottery_summary",
    "quote_pottery",
    "restock_glaze",
    "wet_size_mm",
]

# -- CLI layer -------------------------------------------------------
pottery_catalogue = commands.catalogue_of(clays=CLAYS, cones=tuple(CONE_CELSIUS))
pottery_quote = commands.calculator(
    quote_pottery, "clay", "wet_mm:int", "weight_grams:int", "cone", "kind"
)
pottery_kilns = commands.lister("pottery_kilns", order="code", filters=("status",))
pottery_kiln_add = commands.creator(
    "pottery_kilns", ("code", "name", "shelf_cm2", "max_celsius", "serviced_at")
)
pottery_firings = commands.lister(
    "pottery_firings", order="starts_at", filters=("kind", "status"), int_filters=("kiln_id",)
)
pottery_firing_add = commands.creator(
    "pottery_firings",
    ("kiln_id", "kind", "cone", "starts_at", "ends_at", "operator_name"),
)
pottery_firing_start = commands.transitioner("pottery_firings", "firing")
pottery_firing_cool = commands.transitioner("pottery_firings", "cooling")
pottery_firing_complete = commands.delegate(
    complete_firing, "firing_id:int", "cracked_piece_ids:ints"
)
pottery_pieces = commands.lister("pottery_pieces", order="made_at", filters=("clay", "status"))
pottery_piece_add = commands.creator(
    "pottery_pieces",
    (
        "maker_name",
        "maker_email",
        "clay",
        "description",
        "weight_grams",
        "diameter_cm",
        "height_mm",
        "made_at",
    ),
)
pottery_piece_collect = commands.transitioner("pottery_pieces", "collected")
pottery_load = commands.delegate(load_piece, "firing_id:int", "piece_id:int")
pottery_loads = commands.lister(
    "pottery_loads", order="id", filters=("status",), int_filters=("firing_id",)
)
pottery_glazes = commands.lister("pottery_glazes", order="code", filters=("status",))
pottery_glaze_add = commands.creator(
    "pottery_glazes", ("code", "name", "colour", "stock_grams", "food_safe")
)
pottery_glaze_use = commands.delegate(
    glaze_piece, "piece_id:int", "glaze_id:int", "area_cm2:int", "coats:int"
)
pottery_glaze_restock = commands.delegate(restock_glaze, "glaze_id:int", "grams:int")
pottery_kilns_due = commands.delegate(kilns_due, "at:date", "within_days:int=30")
pottery_position = commands.delegate(firing_position, "firing_id:int")
pottery_summary_cmd = commands.delegate(pottery_summary, "window")

COMMANDS = commands.registry(
    "pottery",
    ("catalogue", "Clays and firing cones.", pottery_catalogue),
    ("quote", "Fired size and firing fee.", pottery_quote),
    ("kilns", "Kiln register (manager).", pottery_kilns),
    ("kiln-add", "Register a kiln (manager).", pottery_kiln_add),
    ("firings", "Firing register (manager).", pottery_firings),
    ("firing-add", "Schedule a firing (manager).", pottery_firing_add),
    ("firing-start", "Start a firing.", pottery_firing_start),
    ("firing-cool", "Move a firing to cooling.", pottery_firing_cool),
    ("firing-complete", "Unload a cooled firing.", pottery_firing_complete),
    ("pieces", "Piece register (manager).", pottery_pieces),
    ("piece-add", "Register a piece (manager).", pottery_piece_add),
    ("piece-collect", "Collect a fired piece.", pottery_piece_collect),
    ("load", "Load a piece into a firing.", pottery_load),
    ("loads", "Load register (manager).", pottery_loads),
    ("glazes", "Glaze register (manager).", pottery_glazes),
    ("glaze-add", "Add a glaze (manager).", pottery_glaze_add),
    ("glaze-use", "Glaze a bisque piece.", pottery_glaze_use),
    ("glaze-restock", "Restock a glaze (manager).", pottery_glaze_restock),
    ("kilns-due", "Kiln services lapsing soon (manager).", pottery_kilns_due),
    ("position", "One firing's load and fees (manager).", pottery_position),
    ("summary", "Pottery summary over a window (manager).", pottery_summary_cmd),
)
