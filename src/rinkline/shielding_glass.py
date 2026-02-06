"""Shielding glass: the acrylic panels above the boards.

Rules unique to this slice:
- Panels are measured in exact millimetres of thickness and
  square metres in tenths. A panel under 12 mm is training-rink
  glass and never faces a match crowd; the register refuses to
  mark one match-rated, whatever the fixture list wants.
- A crack longer than 150 mm, or any crack reaching an edge,
  takes the panel out of service in the inspection transaction.
  Shorter centre cracks are monitored with a stated recheck date;
  there is no "keep an eye on it" without a date.
- Replacement is priced per square metre in exact cents, with
  the panel area derived from its recorded tenths, so the quote
  and the invoice cannot drift apart. Money stays manager-only.
- Panel locations and verdicts are viewer-safe; replacement
  orders and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.shielding_glass_domain import CLEANING_SPEC as CLEANING_SPEC
from rinkline.shielding_glass_domain import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.shielding_glass_domain import MAX_MONITORED_CRACK_MM as MAX_MONITORED_CRACK_MM
from rinkline.shielding_glass_domain import MIN_MATCH_THICKNESS_MM as MIN_MATCH_THICKNESS_MM
from rinkline.shielding_glass_domain import PANEL_SPEC as PANEL_SPEC
from rinkline.shielding_glass_domain import PANEL_ZONES as PANEL_ZONES
from rinkline.shielding_glass_domain import REPLACEMENT_CENTS_PER_M2 as REPLACEMENT_CENTS_PER_M2
from rinkline.shielding_glass_domain import REPLACEMENT_SPEC as REPLACEMENT_SPEC
from rinkline.shielding_glass_domain import SCRATCH_LIMIT as SCRATCH_LIMIT
from rinkline.shielding_glass_domain import SPECS as SPECS
from rinkline.shielding_glass_domain import crack_verdict as crack_verdict
from rinkline.shielding_glass_domain import match_rated as match_rated
from rinkline.shielding_glass_domain import replacement_cost_cents as replacement_cost_cents
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def register_panel(
    store: Store,
    code: str,
    zone: str,
    thickness_mm: int,
    area_tenths_m2: int,
    installed_at: str,
) -> Record:
    """Register a panel with its exact thickness and area."""
    parse_ts(installed_at, "installed_at")
    entry = store.add(
        "shielding_panels",
        code=code,
        zone=zone,
        thickness_mm=thickness_mm,
        area_tenths_m2=area_tenths_m2,
        installed_at=installed_at,
    )
    entry["match_rated"] = match_rated(thickness_mm)
    entry["replacement_cost_cents"] = replacement_cost_cents(area_tenths_m2)
    return entry


def inspect_panel(
    store: Store,
    panel_id: int,
    inspected_at: str,
    inspector_name: str,
    crack_mm: int,
    reaches_edge: bool,
    scratch_count: int,
    recheck_at: str | None,
) -> Record:
    """Inspect a panel; the verdict moves its status at once."""
    inspected = parse_ts(inspected_at, "inspected_at")
    verdict = crack_verdict(crack_mm, reaches_edge)
    if verdict == "monitor":
        if recheck_at is None:
            raise ValidationError("a monitored crack needs an explicit recheck_at")
        if parse_ts(recheck_at, "recheck_at") <= inspected:
            raise ValidationError("recheck_at must sit after inspected_at")
    with store.transaction():
        panel = store.get_in(
            "shielding_panels",
            panel_id,
            ("in_service", "monitored", "out_of_service"),
            "shielding panel",
        )
        entry = store.add(
            "shielding_inspections",
            panel_id=panel_id,
            inspected_at=inspected_at,
            inspector_name=inspector_name,
            crack_mm=crack_mm,
            reaches_edge=1 if reaches_edge else 0,
            scratch_count=scratch_count,
            verdict=verdict,
            recheck_at=recheck_at,
        )
        target = {"sound": "in_service", "monitor": "monitored", "replace": "out_of_service"}[
            verdict
        ]
        if panel["status"] != target:
            if panel["status"] == "out_of_service" and target != "out_of_service":
                raise ConflictError("an out-of-service panel is replaced, never re-passed")
            store.transition("shielding_panels", panel_id, target)
    entry["panel_status"] = store.get("shielding_panels", panel_id)["status"]
    entry["scratch_over_limit"] = scratch_count > SCRATCH_LIMIT
    return entry


def order_replacement(store: Store, panel_id: int, ordered_at: str, supplier: str) -> Record:
    """Order a replacement at the derived per-metre quote."""
    parse_ts(ordered_at, "ordered_at")
    with store.transaction():
        panel = store.get_in(
            "shielding_panels", panel_id, ("monitored", "out_of_service"), "shielding panel"
        )
        return store.add(
            "shielding_replacements",
            panel_id=panel_id,
            ordered_at=ordered_at,
            supplier=supplier,
            quoted_cents=replacement_cost_cents(int(panel["area_tenths_m2"])),
        )


def fit_replacement(store: Store, replacement_id: int, fitted_at: str) -> Record:
    """Fit the new panel; the old one leaves the register."""
    parse_ts(fitted_at, "fitted_at")
    with store.transaction():
        order = store.get_in("shielding_replacements", replacement_id, ("ordered",), "replacement")
        if parse_ts(fitted_at, "fitted_at") < parse_ts(str(order["ordered_at"])):
            raise ValidationError("fitted_at cannot sit before ordered_at")
        entry = store.transition(
            "shielding_replacements", replacement_id, "fitted", {"fitted_at": fitted_at}
        )
        store.transition("shielding_panels", int(order["panel_id"]), "replaced")
    return entry


def clean_panel(
    store: Store, panel_id: int, cleaned_at: str, operator_name: str, method: str, minutes: int
) -> Record:
    """Clean a live panel; replaced glass takes no polish."""
    parse_ts(cleaned_at, "cleaned_at")
    with store.transaction():
        store.get_in("shielding_panels", panel_id, ("in_service", "monitored"), "shielding panel")
        return store.add(
            "shielding_cleanings",
            panel_id=panel_id,
            cleaned_at=cleaned_at,
            operator_name=operator_name,
            method=method,
            minutes=minutes,
        )


def panel_position(store: Store, panel_id: int) -> Record:
    """One panel's rating, latest verdict, and replacement quote."""
    panel = store.get("shielding_panels", panel_id)
    latest = store.latest(
        "shielding_inspections", where={"panel_id": panel_id}, order="inspected_at"
    )
    return {
        "panel_id": panel_id,
        "code": panel["code"],
        "status": panel["status"],
        "match_rated": match_rated(int(panel["thickness_mm"])),
        "latest_verdict": latest["verdict"] if latest else None,
        "recheck_at": latest["recheck_at"] if latest else None,
        "replacement_cost_cents": replacement_cost_cents(int(panel["area_tenths_m2"])),
    }


def glass_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections by verdict, replacements, and cleaning minutes."""
    w = store.window(start, end)
    return {
        "inspections": w.count("shielding_inspections", "inspected_at"),
        "monitored": w.count("shielding_inspections", "inspected_at", verdict="monitor"),
        "replace_verdicts": w.count("shielding_inspections", "inspected_at", verdict="replace"),
        "replacements_ordered": w.count("shielding_replacements", "ordered_at"),
        "replacement_quoted_cents": w.total("shielding_replacements", "quoted_cents", "ordered_at"),
        "cleanings": w.count("shielding_cleanings", "cleaned_at"),
        "cleaning_minutes": w.total("shielding_cleanings", "minutes", "cleaned_at"),
        "panels_by_zone": w.groups("shielding_panels", "zone", PANEL_ZONES),
        "panels_by_status": w.groups(
            "shielding_panels",
            "status",
            ("in_service", "monitored", "out_of_service", "replaced"),
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    panel_zones=PANEL_ZONES,
    min_match_thickness_mm=MIN_MATCH_THICKNESS_MM,
    max_monitored_crack_mm=MAX_MONITORED_CRACK_MM,
    replacement_cents_per_m2=REPLACEMENT_CENTS_PER_M2,
    scratch_limit=SCRATCH_LIMIT,
)
list_panels = commands.lister("shielding_panels", order="code", filters=("zone", "status"))
register = commands.delegate(
    register_panel, "code", "zone", "thickness_mm:int", "area_tenths_m2:int", "installed_at"
)
inspect = commands.delegate(
    inspect_panel,
    "panel_id:int",
    "inspected_at",
    "inspector_name",
    "crack_mm:int",
    "reaches_edge:flag",
    "scratch_count:int",
    "recheck_at:datestr?",
)
order = commands.delegate(order_replacement, "panel_id:int", "ordered_at", "supplier")
fit = commands.delegate(fit_replacement, "id:int", "fitted_at")
clean = commands.delegate(
    clean_panel, "panel_id:int", "cleaned_at", "operator_name", "method", "minutes:int"
)
position = commands.delegate(panel_position, "panel_id:int")
summary = commands.delegate(glass_summary, "window")

COMMANDS = commands.registry(
    "shielding",
    ("catalogue", "Panel zones and crack limits.", catalogue),
    ("panels", "Shielding glass panels.", list_panels),
    ("register", "Register a panel (manager).", register),
    ("inspect", "Inspect a panel for cracks.", inspect),
    ("order", "Order a replacement panel (manager).", order),
    ("fit", "Fit a replacement panel.", fit),
    ("clean", "Clean a shielding panel.", clean),
    ("position", "One panel's rating and verdict.", position),
    ("summary", "Shielding glass summary (manager).", summary),
)
