"""Service layer for the orchard club: trees through the seasons.

Yield arithmetic, validators, and specs live in
``orchard_club_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import orchard_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def book_press(store: Store, press_id: int, member_id: int, starts_at: str, ends_at: str) -> Record:
    """Book the cider press; fee follows tier and capacity."""
    press = store.get("orchard_presses", press_id)
    member = store.get("orchard_members", member_id)
    fee = domain.press_fee_cents(
        domain.press_minutes(starts_at, ends_at), str(member["tier"]), int(press["capacity_kg"])
    )
    return store.add(
        "orchard_press_bookings",
        press_id=press_id,
        fee_cents=fee,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
    )


def check_in_press_booking(store: Store, booking_id: int) -> Record:
    """Check a presser in; the press moves to in use with them."""
    booking = store.get_in("orchard_press_bookings", booking_id, ("booked",), "press booking")
    with store.transaction():
        row = store.transition("orchard_press_bookings", booking_id, "checked_in")
        press = store.get("orchard_presses", int(booking["press_id"]))
        if press["status"] == "available":
            store.transition("orchard_presses", int(booking["press_id"]), "in_use")
    return row


def complete_press_booking(store: Store, booking_id: int) -> Record:
    """Complete a press booking; the press frees for the next."""
    booking = store.get_in("orchard_press_bookings", booking_id, ("checked_in",), "press booking")
    with store.transaction():
        row = store.transition("orchard_press_bookings", booking_id, "completed")
        press = store.get("orchard_presses", int(booking["press_id"]))
        if press["status"] == "in_use":
            store.transition("orchard_presses", int(booking["press_id"]), "available")
    return row


def cancel_press_booking(store: Store, booking_id: int) -> Record:
    """Cancel a press booking before check-in."""
    return store.transition("orchard_press_bookings", booking_id, "cancelled")


def advance_tree(store: Store, tree_id: int, target: str) -> Record:
    """Move a tree along; bearing needs three seasons planted."""
    if target not in domain.TREE_STATUSES:
        raise ValidationError(f"target must be one of {', '.join(domain.TREE_STATUSES)}")
    tree = store.get("orchard_trees", tree_id)
    if target == "bearing" and tree["status"] == "young":
        planted = parse_ts(str(tree["planted_at"]))
        latest = store.latest("orchard_prunings", where={"tree_id": tree_id}, order="pruned_at")
        if latest is None:
            raise ConflictError("tree has never been pruned; form it before fruiting")
        age_days = (parse_ts(str(latest["pruned_at"])) - planted).days
        if age_days < 3 * 365:
            raise ConflictError("tree is under three seasons old")
    return store.transition("orchard_trees", tree_id, target)


def record_pruning(
    store: Store, tree_id: int, pruned_at: str, pruner_name: str, cuts: int, wood_grams: int
) -> Record:
    """Record a pruning; season fitness is derived, not typed."""
    tree = store.get("orchard_trees", tree_id)
    month = parse_ts(pruned_at, "pruned_at").month
    in_season = domain.pruning_in_season(str(tree["variety"]), month)
    row = store.add(
        "orchard_prunings",
        tree_id=tree_id,
        pruned_at=pruned_at,
        pruner_name=pruner_name,
        cuts=cuts,
        wood_grams=wood_grams,
        in_season=1 if in_season else 0,
    )
    row["in_season"] = in_season
    return row


def graft_outcome(store: Store, graft_id: int, took: bool) -> Record:
    """Settle a graft as took or failed, once only."""
    store.get_in("orchard_grafts", graft_id, ("pending",), "graft")
    return store.transition("orchard_grafts", graft_id, "took" if took else "failed")


def record_harvest(
    store: Store,
    tree_id: int,
    harvested_at: str,
    picker_name: str,
    fruit_grams: int,
    brix_bp: int,
) -> Record:
    """Record a harvest; grade derives from measured sugar."""
    row = store.add(
        "orchard_harvests",
        tree_id=tree_id,
        harvested_at=harvested_at,
        picker_name=picker_name,
        fruit_grams=fruit_grams,
        brix_bp=brix_bp,
    )
    row["grade"] = domain.sugar_grade(brix_bp)
    return row


def press_fruit(
    store: Store,
    press_id: int,
    member_id: int,
    variety: str,
    fruit_grams: int,
    pressed_at: str,
) -> Record:
    """Press fruit; juice yield derives from the variety."""
    press = store.get("orchard_presses", press_id)
    if fruit_grams > int(press["capacity_kg"]) * 1_000:
        raise ConflictError(f"press holds {press['capacity_kg']} kg per load")
    ml = domain.juice_ml(variety, fruit_grams)
    row = store.add(
        "orchard_pressings",
        press_id=press_id,
        member_id=member_id,
        variety=variety,
        fruit_grams=fruit_grams,
        pressed_at=pressed_at,
        juice_ml=ml,
    )
    row["juice_ml"] = ml
    return row


def spray_tree(
    store: Store,
    tree_id: int,
    substance: str,
    dose_ml: int,
    sprayed_at: str,
    sprayer_name: str,
) -> Record:
    """Spray a tree; dose verdict and safe date are derived."""
    passed = domain.dose_ok(substance, dose_ml)
    row = store.add(
        "orchard_sprays",
        tree_id=tree_id,
        substance=substance,
        dose_ml=dose_ml,
        sprayed_at=sprayed_at,
        sprayer_name=sprayer_name,
        passed=1 if passed else 0,
    )
    row["passed"] = passed
    row["safe_to_pick_at"] = domain.spray_safe_at(substance, sprayed_at)
    return row


def inspect_tree(
    store: Store, tree_id: int, checked_at: str, checker_name: str, canker_bp: int
) -> Record:
    """Inspect a tree for canker; a bad lesion rests the tree."""
    tree = store.get("orchard_trees", tree_id)
    passed = domain.canker_ok(canker_bp)
    with store.transaction():
        row = store.add(
            "orchard_inspections",
            tree_id=tree_id,
            checked_at=checked_at,
            checker_name=checker_name,
            canker_bp=canker_bp,
            passed=1 if passed else 0,
        )
        if not passed and tree["status"] == "bearing":
            store.transition("orchard_trees", tree_id, "resting")
        if passed and tree["status"] == "resting":
            store.transition("orchard_trees", tree_id, "bearing")
    row["passed"] = passed
    row["tree_status"] = store.get("orchard_trees", tree_id)["status"]
    return row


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
