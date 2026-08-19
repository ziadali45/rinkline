"""Locker, concession, and gift card migrations (9-15).

Lockers, concessions, gift cards, maintenance, energy,
lost items, and party bookings; SQL text is byte-identical
to the shipped entries
and remains checksum-pinned. Append-only: never edit an entry.
"""

from __future__ import annotations

LOCKERS_CONCESSIONS_GIFT_CARDS_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        9,
        "lockers",
        """
        CREATE TABLE lockers (
            id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE,
            size TEXT NOT NULL, zone TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available', holder_name TEXT,
            assigned_at TEXT, rented_until TEXT,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            rent_cents INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        10,
        "concession_items_and_sales",
        """
        CREATE TABLE concession_items (
            id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            category TEXT NOT NULL, price_cents INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL, stock INTEGER NOT NULL DEFAULT 0,
            reorder_level INTEGER NOT NULL DEFAULT 0, expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE concession_sales (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES concession_items(id),
            quantity INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL,
            total_cents INTEGER NOT NULL, sold_at TEXT NOT NULL,
            payment TEXT NOT NULL DEFAULT 'card',
            status TEXT NOT NULL DEFAULT 'completed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        11,
        "gift_cards_and_redemptions",
        """
        CREATE TABLE gift_cards (
            id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
            initial_cents INTEGER NOT NULL, balance_cents INTEGER NOT NULL,
            issued_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            purchaser_name TEXT NOT NULL, recipient_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE gift_card_redemptions (
            id INTEGER PRIMARY KEY,
            card_id INTEGER NOT NULL REFERENCES gift_cards(id),
            amount_cents INTEGER NOT NULL, balance_after_cents INTEGER NOT NULL,
            redeemed_at TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        12,
        "maintenance_tasks",
        """
        CREATE TABLE maintenance_tasks (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, area TEXT NOT NULL,
            priority TEXT NOT NULL, reported_at TEXT NOT NULL, due_at TEXT NOT NULL,
            estimated_minutes INTEGER NOT NULL, assigned_to TEXT,
            status TEXT NOT NULL DEFAULT 'open', completed_at TEXT,
            actual_minutes INTEGER, recurrence_days INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        13,
        "energy_readings",
        """
        CREATE TABLE energy_readings (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            recorded_at TEXT NOT NULL, brine_temp_c REAL NOT NULL,
            ice_temp_c REAL NOT NULL, ambient_temp_c REAL NOT NULL,
            compressor_load_pct REAL NOT NULL, meter_kwh REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'ok', alert_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        14,
        "lost_items",
        """
        CREATE TABLE lost_items (
            id INTEGER PRIMARY KEY, description TEXT NOT NULL, category TEXT NOT NULL,
            found_at TEXT NOT NULL, found_location TEXT NOT NULL,
            finder_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'stored',
            claim_deadline TEXT NOT NULL, claimant_name TEXT, claimed_at TEXT,
            id_verified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        15,
        "party_bookings",
        """
        CREATE TABLE party_bookings (
            id INTEGER PRIMARY KEY, host_name TEXT NOT NULL,
            contact_email TEXT NOT NULL,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            guests INTEGER NOT NULL, package TEXT NOT NULL,
            price_cents INTEGER NOT NULL, deposit_cents INTEGER NOT NULL,
            deposit_paid_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'reserved',
            cancel_refund_cents INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
