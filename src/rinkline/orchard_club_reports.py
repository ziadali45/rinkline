"""Reports for the orchard club: due lists and positions.

Press bookings due, tree and plot positions, the window
summary, and the quote, split from the transactional
services in ``orchard_club_services`` so crop reads stay
apart from pruning, spraying, and pressing."""

from __future__ import annotations

from datetime import datetime

from rinkline import orchard_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.store import Record, Store


def press_bookings_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Booked press sessions starting inside a stated horizon."""
    rows = store.list_due(
        "orchard_press_bookings", "starts_at", at, within_days, where={"status": "booked"}
    )
    for row in rows:
        row["press_code"] = store.get("orchard_presses", int(row["press_id"]))["code"]
        row["member_name"] = store.get("orchard_members", int(row["member_id"]))["name"]
        row["minutes"] = domain.press_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def tree_position(store: Store, tree_id: int, at: datetime) -> Record:
    """Prunings, grafts, harvests, and expected crop for a tree."""
    tree = store.get("orchard_trees", tree_id)
    planted = parse_ts(str(tree["planted_at"]))
    age_years = max(0, (at - planted).days // 365)
    latest = store.latest("orchard_harvests", where={"tree_id": tree_id}, order="harvested_at")
    return {
        "tree_id": tree_id,
        "label": tree["label"],
        "variety": tree["variety"],
        "rootstock": tree["rootstock"],
        "status": tree["status"],
        "plot_code": store.get("orchard_plots", int(tree["plot_id"]))["code"],
        "age_years": age_years,
        "expected_crop_grams": domain.expected_crop_grams(str(tree["rootstock"]), age_years),
        "prunings": store.count("orchard_prunings", {"tree_id": tree_id, "status": "recorded"}),
        "grafts_took": store.count("orchard_grafts", {"tree_id": tree_id, "status": "took"}),
        "harvested_grams": store.sum_field(
            "orchard_harvests", "fruit_grams", {"tree_id": tree_id, "status": "recorded"}
        ),
        "latest_grade": domain.sugar_grade(int(latest["brix_bp"])) if latest else None,
        "sprays": store.count("orchard_sprays", {"tree_id": tree_id, "status": "recorded"}),
        "inspections": store.count(
            "orchard_inspections", {"tree_id": tree_id, "status": "recorded"}
        ),
    }


def plot_position(store: Store, plot_id: int) -> Record:
    """Trees and harvest weight for one plot."""
    plot = store.get("orchard_plots", plot_id)
    return {
        "plot_id": plot_id,
        "code": plot["code"],
        "soil": plot["soil"],
        "status": plot["status"],
        "trees": store.count("orchard_trees", {"plot_id": plot_id}),
        "bearing_trees": store.count("orchard_trees", {"plot_id": plot_id, "status": "bearing"}),
    }


def orchard_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Plots, trees, harvests, pressings, and sprays in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("plots_by_soil", "orchard_plots", "soil", domain.SOILS),
                ("plots_by_status", "orchard_plots", "status", domain.PLOT_STATUSES),
                ("members_by_tier", "orchard_members", "tier", domain.TIERS),
                ("trees_by_variety", "orchard_trees", "variety", domain.VARIETIES),
                ("trees_by_rootstock", "orchard_trees", "rootstock", domain.ROOTSTOCKS),
                ("trees_by_status", "orchard_trees", "status", domain.TREE_STATUSES),
                ("presses_by_status", "orchard_presses", "status", domain.PRESS_STATUSES),
                ("pressings_by_variety", "orchard_pressings", "variety", domain.VARIETIES),
                ("sprays_by_substance", "orchard_sprays", "substance", domain.SPRAY_KINDS),
            )
        ),
        "harvested_grams": store.sum_field("orchard_harvests", "fruit_grams", {}),
        "juice_ml": store.sum_field("orchard_pressings", "juice_ml", {}),
        "bookings": window.count("orchard_press_bookings", "starts_at"),
        "harvests": window.count("orchard_harvests", "harvested_at", status="recorded"),
        "pressings": window.count("orchard_pressings", "pressed_at", status="recorded"),
        "inspections": window.count("orchard_inspections", "checked_at", status="recorded"),
    }


def quote_orchard(
    variety: str,
    fruit_grams: int,
    brix_bp: int,
    rootstock: str,
    age_years: int,
    tier: str,
    capacity_kg: int,
    minutes: int,
) -> Record:
    """Juice, grade, expected crop, and press fee for a load."""
    return {
        "juice_ml": domain.juice_ml(variety, fruit_grams),
        "sugar_grade": domain.sugar_grade(brix_bp),
        "expected_crop_grams": domain.expected_crop_grams(rootstock, age_years),
        "press_fee_cents": domain.press_fee_cents(minutes, tier, capacity_kg),
    }
