"""Operations migrations 16-23: waitlists, players, payments, alerts.

Same append-only rule as the foundation history: entries here are
checksum-pinned once applied and only ever grow at the end.
"""

from __future__ import annotations

OPERATIONS_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        16,
        "coach_availability_waitlist_milestones",
        """
        CREATE TABLE coach_availability (
            id INTEGER PRIMARY KEY,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE lesson_waitlist (
            id INTEGER PRIMARY KEY,
            lesson_id INTEGER NOT NULL REFERENCES lessons(id),
            student_name TEXT NOT NULL, current_level INTEGER NOT NULL,
            joined_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting',
            offer_expires_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE skill_milestones (
            id INTEGER PRIMARY KEY, student_name TEXT NOT NULL,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            level INTEGER NOT NULL, skill TEXT NOT NULL,
            score INTEGER NOT NULL, achieved_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            verified_by TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        17,
        "team_players",
        """
        CREATE TABLE team_players (
            id INTEGER PRIMARY KEY,
            team_id INTEGER NOT NULL REFERENCES teams(id),
            player_name TEXT NOT NULL, position TEXT NOT NULL,
            jersey_number INTEGER NOT NULL,
            registered_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        18,
        "party_payments_and_guests",
        """
        CREATE TABLE party_payments (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES party_bookings(id),
            amount_cents INTEGER NOT NULL, paid_at TEXT NOT NULL,
            method TEXT NOT NULL DEFAULT 'card',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE party_guests (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES party_bookings(id),
            guest_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'invited',
            dietary TEXT NOT NULL DEFAULT '',
            is_child INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        19,
        "alert_acknowledgements",
        """
        CREATE TABLE alert_acknowledgements (
            id INTEGER PRIMARY KEY,
            reading_id INTEGER NOT NULL REFERENCES energy_readings(id),
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            acknowledged_by TEXT NOT NULL,
            acknowledged_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'acknowledged',
            resolved_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        20,
        "lost_claim_attempts_and_transfers",
        """
        CREATE TABLE lost_claim_attempts (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES lost_items(id),
            claimant_name TEXT NOT NULL, attempted_at TEXT NOT NULL,
            id_verified INTEGER NOT NULL DEFAULT 0,
            outcome TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE lost_transfers (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES lost_items(id),
            from_location TEXT NOT NULL, to_location TEXT NOT NULL,
            transferred_at TEXT NOT NULL, transferred_by TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        21,
        "gift_card_topups_and_transfers",
        """
        CREATE TABLE gift_card_topups (
            id INTEGER PRIMARY KEY,
            card_id INTEGER NOT NULL REFERENCES gift_cards(id),
            amount_cents INTEGER NOT NULL,
            balance_after_cents INTEGER NOT NULL,
            topped_up_at TEXT NOT NULL,
            method TEXT NOT NULL DEFAULT 'card',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE gift_card_transfers (
            id INTEGER PRIMARY KEY,
            card_id INTEGER NOT NULL REFERENCES gift_cards(id),
            from_recipient TEXT NOT NULL, to_recipient TEXT NOT NULL,
            transferred_at TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        22,
        "concession_suppliers_and_orders",
        """
        CREATE TABLE concession_suppliers (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
            contact_email TEXT NOT NULL,
            lead_days INTEGER NOT NULL,
            minimum_order_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE stock_orders (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES concession_items(id),
            supplier_id INTEGER NOT NULL REFERENCES concession_suppliers(id),
            quantity INTEGER NOT NULL,
            unit_cost_cents INTEGER NOT NULL,
            total_cents INTEGER NOT NULL,
            ordered_at TEXT NOT NULL, expected_at TEXT NOT NULL,
            received_at TEXT,
            status TEXT NOT NULL DEFAULT 'ordered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        23,
        "locker_inspections_renewals_transfers",
        """
        CREATE TABLE locker_inspections (
            id INTEGER PRIMARY KEY,
            locker_id INTEGER NOT NULL REFERENCES lockers(id),
            inspected_at TEXT NOT NULL, condition TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            inspector_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE locker_renewals (
            id INTEGER PRIMARY KEY,
            locker_id INTEGER NOT NULL REFERENCES lockers(id),
            renewed_at TEXT NOT NULL, days INTEGER NOT NULL,
            rent_cents INTEGER NOT NULL,
            overdue_fee_cents INTEGER NOT NULL DEFAULT 0,
            previous_until TEXT NOT NULL, new_until TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE locker_transfers (
            id INTEGER PRIMARY KEY,
            locker_id INTEGER NOT NULL REFERENCES lockers(id),
            from_holder TEXT NOT NULL, to_holder TEXT NOT NULL,
            transferred_at TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
