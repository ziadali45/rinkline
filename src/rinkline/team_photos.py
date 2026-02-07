"""Team photo days: slots, consent, packages, and retakes.

Rules unique to this slice:
- A photo day runs squad slots back to back from its scheduled
  start for four hours. Slots may not overlap on the same day
  and each holds at most thirty players; a squad that does not
  fit books two slots, it does not squeeze.
- No slot is shot until every player in it has a granted
  consent on record. A refused consent is recorded too — it
  blocks the shot exactly like a missing one, and the refusal
  names the shortfall so the desk can chase the right guardian.
  One consent per player per slot; duplicates refuse.
- Package prices are fixed in exact cents (digital, print set,
  framed). A second order from the same email on the same photo
  day is a sibling order at twenty percent off, computed from
  the orders already placed, never typed.
- Orders pay in tranches to the cent; overpayment refuses and
  delivery needs the bill settled. A defective shoot moves the
  slot to retake-needed and back through the same consent gate.
- Player and guardian names are sensitive: consents, orders,
  and the summary need a manager; the day list is viewer-safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.team_photos_domain import CONSENT_SPEC as CONSENT_SPEC
from rinkline.team_photos_domain import DAY_SPEC as DAY_SPEC
from rinkline.team_photos_domain import DAY_WINDOW_HOURS as DAY_WINDOW_HOURS
from rinkline.team_photos_domain import MAX_PLAYERS_PER_SLOT as MAX_PLAYERS_PER_SLOT
from rinkline.team_photos_domain import ORDER_SPEC as ORDER_SPEC
from rinkline.team_photos_domain import ORDER_STATUSES as ORDER_STATUSES
from rinkline.team_photos_domain import PACKAGE_CENTS as PACKAGE_CENTS
from rinkline.team_photos_domain import SIBLING_DISCOUNT_BPS as SIBLING_DISCOUNT_BPS
from rinkline.team_photos_domain import SLOT_SPEC as SLOT_SPEC
from rinkline.team_photos_domain import SLOT_STATUSES as SLOT_STATUSES
from rinkline.team_photos_domain import SPECS as SPECS
from rinkline.team_photos_domain import consent_shortfall as consent_shortfall
from rinkline.team_photos_domain import package_price_cents as package_price_cents


def schedule_day(
    store: Store, team_name: str, photographer_name: str, scheduled_at: str, slot_minutes: int
) -> Record:
    """Schedule a photo day with its slot length."""
    return store.add(
        "photo_days",
        team_name=team_name,
        photographer_name=photographer_name,
        scheduled_at=scheduled_at,
        slot_minutes=slot_minutes,
    )


def book_slot(store: Store, day_id: int, squad_label: str, starts_at: str, players: int) -> Record:
    """Book a squad slot inside the day window, without overlap."""
    day = store.get_in("photo_days", day_id, ("scheduled",), "photo day")
    start = parse_ts(starts_at, "starts_at")
    day_start = parse_ts(str(day["scheduled_at"]), "scheduled_at")
    slot_len = timedelta(minutes=int(day["slot_minutes"]))
    if start < day_start or start + slot_len > day_start + timedelta(hours=DAY_WINDOW_HOURS):
        raise ValidationError("slot must sit inside the photo day window")
    for other in store.list(
        "photo_slots", where={"day_id": day_id}, exclude={"status": "cancelled"}, limit=500
    ):
        other_start = parse_ts(str(other["starts_at"]), "starts_at")
        if start < other_start + slot_len and other_start < start + slot_len:
            raise ConflictError(f"slot overlaps squad {other['squad_label']!r}")
    return store.add(
        "photo_slots", day_id=day_id, squad_label=squad_label, starts_at=starts_at, players=players
    )


def record_consent(
    store: Store,
    slot_id: int,
    player_name: str,
    guardian_name: str,
    granted: int,
    recorded_at: str,
) -> Record:
    """Record one player's consent; duplicates refuse."""
    store.get_in("photo_slots", slot_id, ("booked", "retake_needed"), "photo slot")
    existing = store.list(
        "photo_consents",
        where={"slot_id": slot_id, "player_name": player_name, "status": "recorded"},
    )
    if existing:
        raise ConflictError(f"consent for {player_name!r} is already recorded")
    return store.add(
        "photo_consents",
        slot_id=slot_id,
        player_name=player_name,
        guardian_name=guardian_name,
        granted=granted,
        recorded_at=recorded_at,
    )


def granted_consents(store: Store, slot_id: int) -> int:
    """Granted consents standing on a slot."""
    return store.count("photo_consents", {"slot_id": slot_id, "granted": 1, "status": "recorded"})


def mark_shot(store: Store, slot_id: int) -> Record:
    """Shoot a slot only once every player has granted consent."""
    slot = store.get_in("photo_slots", slot_id, ("booked", "retake_needed"), "photo slot")
    shortfall = consent_shortfall(int(slot["players"]), granted_consents(store, slot_id))
    if shortfall:
        raise ConflictError(f"slot #{slot_id} still needs {shortfall} granted consents")
    return store.transition("photo_slots", slot_id, "shot")


def place_order(
    store: Store,
    slot_id: int,
    customer_name: str,
    customer_email: str,
    package: str,
    ordered_at: str,
) -> Record:
    """Order a package; same-day repeat emails price as siblings."""
    slot = store.get_in(
        "photo_slots", slot_id, ("booked", "shot", "retake_needed", "done"), "photo slot"
    )
    day_slots = {
        int(row["id"])
        for row in store.list("photo_slots", where={"day_id": slot["day_id"]}, limit=500)
    }
    sibling = any(
        int(order["slot_id"]) in day_slots
        for order in store.list(
            "photo_orders",
            where={"customer_email": customer_email},
            exclude={"status": "cancelled"},
            limit=500,
        )
    )
    return store.add(
        "photo_orders",
        slot_id=slot_id,
        customer_name=customer_name,
        customer_email=customer_email,
        package=package,
        price_cents=package_price_cents(package, sibling),
        ordered_at=ordered_at,
    )


def pay_order(store: Store, order_id: int, paid_cents: int) -> Record:
    """Pay an order in tranches, exact to the cent."""
    order = store.get_in("photo_orders", order_id, ("ordered",), "photo order")
    if paid_cents <= 0:
        raise ValidationError("paid_cents must be positive")
    total = int(order["paid_cents"]) + paid_cents
    if total > int(order["price_cents"]):
        raise ValidationError(
            f"payment exceeds the price: {order['paid_cents']} of {order['price_cents']} paid"
        )
    if total == int(order["price_cents"]):
        return store.transition("photo_orders", order_id, "paid", {"paid_cents": total})
    return store.patch("photo_orders", order_id, paid_cents=total)


def slot_position(store: Store, slot_id: int) -> Record:
    """One slot's consent position and order money."""
    slot = store.get("photo_slots", slot_id)
    granted = granted_consents(store, slot_id)
    return {
        "slot_id": slot_id,
        "status": slot["status"],
        "players": slot["players"],
        "granted_consents": granted,
        "consent_shortfall": consent_shortfall(int(slot["players"]), granted),
        "orders": store.count("photo_orders", {"slot_id": slot_id}),
        "order_cents": store.sum_field("photo_orders", "price_cents", {"slot_id": slot_id}),
    }


def photos_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Days, slots, consent, and order money over a window."""
    w = store.window(start, end)
    return {
        "photo_days": w.count("photo_days", "scheduled_at"),
        "slots_by_status": w.groups("photo_slots", "status", SLOT_STATUSES),
        "consents_granted": w.count("photo_consents", "recorded_at", granted=1),
        "consents_refused": w.count("photo_consents", "recorded_at", granted=0),
        "orders_by_package": w.groups("photo_orders", "package", tuple(PACKAGE_CENTS)),
        "order_cents": w.total("photo_orders", "price_cents", "ordered_at"),
        "paid_cents": w.total("photo_orders", "paid_cents", "ordered_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    package_cents=PACKAGE_CENTS,
    sibling_discount_basis_points=SIBLING_DISCOUNT_BPS,
    day_window_hours=DAY_WINDOW_HOURS,
    max_players_per_slot=MAX_PLAYERS_PER_SLOT,
)
list_days = commands.lister("photo_days", order="scheduled_at", filters=("status",))
schedule = commands.delegate(
    schedule_day, "team_name", "photographer_name", "scheduled_at", "slot_minutes:int"
)
complete_day = commands.dated_transitioner("photo_days", "completed")
list_slots = commands.lister(
    "photo_slots", order="starts_at", filters=("status",), int_filters=("day_id",)
)
book = commands.delegate(book_slot, "day_id:int", "squad_label", "starts_at", "players:int")
consent = commands.delegate(
    record_consent, "slot_id:int", "player_name", "guardian_name", "granted:int", "recorded_at"
)
shot = commands.delegate(mark_shot, "slot_id:int")
retake = commands.transitioner("photo_slots", "retake_needed")
done = commands.transitioner("photo_slots", "done")
list_orders = commands.lister("photo_orders", order="ordered_at", filters=("status", "package"))
order = commands.delegate(
    place_order, "slot_id:int", "customer_name", "customer_email", "package", "ordered_at"
)
pay = commands.delegate(pay_order, "order_id:int", "paid_cents:int")
deliver = commands.transitioner("photo_orders", "delivered")
position = commands.delegate(slot_position, "slot_id:int")
summary = commands.delegate(photos_summary, "window")

COMMANDS = commands.registry(
    "photos",
    ("catalogue", "Package prices and slot limits.", catalogue),
    ("days", "Photo days.", list_days),
    ("schedule-day", "Schedule a photo day (manager).", schedule),
    ("complete-day", "Complete a photo day (manager).", complete_day),
    ("slots", "Photo slots.", list_slots),
    ("book-slot", "Book a squad slot.", book),
    ("consent", "Record a player consent (manager).", consent),
    ("mark-shot", "Mark a slot shot.", shot),
    ("retake", "Flag a slot for retake.", retake),
    ("mark-done", "Mark a slot done.", done),
    ("orders", "Photo orders (manager).", list_orders),
    ("order", "Order a photo package.", order),
    ("pay", "Pay a photo order.", pay),
    ("deliver", "Deliver a paid order.", deliver),
    ("position", "One slot's consent position.", position),
    ("summary", "Photo summary (manager).", summary),
)
