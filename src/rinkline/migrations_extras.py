"""Extra slice migrations 30-43: catering through first aid.

Same append-only rule as the earlier history: entries here are
checksum-pinned once applied and only ever grow at the end. Each
table's column order matches its ``Spec`` field order exactly; the
store refuses to open a database whose columns drift from the spec.
Money is integer cents, measurements carry their unit in the column
name, and every operator-facing date is an explicit UTC timestamp.
"""

from __future__ import annotations

EXTRA_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        30,
        "catering_orders",
        """
        CREATE TABLE catering_orders (
            id INTEGER PRIMARY KEY,
            customer_name TEXT NOT NULL,
            contact_email TEXT NOT NULL,
            event_at TEXT NOT NULL,
            guests INTEGER NOT NULL,
            package TEXT NOT NULL,
            total_cents INTEGER NOT NULL DEFAULT 0,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            dietary_notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        31,
        "locker_waitlist",
        """
        CREATE TABLE locker_waitlist (
            id INTEGER PRIMARY KEY,
            holder_name TEXT NOT NULL,
            size TEXT NOT NULL,
            zone TEXT NOT NULL,
            joined_at TEXT NOT NULL,
            offered_locker_id INTEGER,
            offer_expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'waiting',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        32,
        "staff_time_off",
        """
        CREATE TABLE staff_time_off (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'annual',
            days INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'requested',
            decided_by TEXT, decided_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        33,
        "equipment_inspections",
        """
        CREATE TABLE equipment_inspections (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_items(id),
            inspected_at TEXT NOT NULL,
            inspector_name TEXT NOT NULL,
            result TEXT NOT NULL,
            checklist_score INTEGER NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        34,
        "sharpening_passes_and_redemptions",
        """
        CREATE TABLE sharpening_passes (
            id INTEGER PRIMARY KEY,
            customer_name TEXT NOT NULL,
            uses_total INTEGER NOT NULL,
            uses_left INTEGER NOT NULL DEFAULT 0,
            price_cents INTEGER NOT NULL DEFAULT 0,
            purchased_at TEXT NOT NULL,
            expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE sharpening_pass_redemptions (
            id INTEGER PRIMARY KEY,
            pass_id INTEGER NOT NULL REFERENCES sharpening_passes(id),
            redeemed_at TEXT NOT NULL,
            uses_left_after INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        35,
        "renewal_reminders",
        """
        CREATE TABLE renewal_reminders (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            sent_at TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT 'email',
            discount_pct INTEGER NOT NULL DEFAULT 0,
            offer_expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'sent',
            converted_at TEXT,
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        36,
        "coach_education",
        """
        CREATE TABLE coach_education (
            id INTEGER PRIMARY KEY,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            course_name TEXT NOT NULL,
            provider TEXT NOT NULL,
            credits INTEGER NOT NULL,
            completed_at TEXT NOT NULL,
            certificate_ref TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            verified_by TEXT, verified_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        37,
        "ice_quality_checks",
        """
        CREATE TABLE ice_quality_checks (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            plan_id INTEGER,
            checked_at TEXT NOT NULL,
            checker_name TEXT NOT NULL,
            smoothness_score INTEGER NOT NULL,
            crack_count INTEGER NOT NULL DEFAULT 0,
            surface_temp_tenths_c INTEGER NOT NULL,
            result TEXT NOT NULL DEFAULT 'pass',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        38,
        "tournaments_and_bracket_matches",
        """
        CREATE TABLE tournaments (
            id INTEGER PRIMARY KEY,
            league_id INTEGER NOT NULL REFERENCES leagues(id),
            name TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            team_count INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'seeded',
            champion_team_id INTEGER,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE bracket_matches (
            id INTEGER PRIMARY KEY,
            tournament_id INTEGER NOT NULL REFERENCES tournaments(id),
            round_name TEXT NOT NULL,
            slot INTEGER NOT NULL,
            home_team_id INTEGER NOT NULL,
            away_team_id INTEGER NOT NULL,
            home_goals INTEGER NOT NULL DEFAULT 0,
            away_goals INTEGER NOT NULL DEFAULT 0,
            winner_team_id INTEGER,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        39,
        "skate_fittings",
        """
        CREATE TABLE skate_fittings (
            id INTEGER PRIMARY KEY,
            customer_name TEXT NOT NULL,
            foot_length_mm INTEGER NOT NULL,
            foot_width_mm INTEGER NOT NULL,
            arch TEXT NOT NULL DEFAULT 'medium',
            recommended_size_eu REAL NOT NULL DEFAULT 0,
            recommended_model TEXT NOT NULL DEFAULT '',
            fitted_at TEXT NOT NULL,
            fitter_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        40,
        "group_bookings",
        """
        CREATE TABLE group_bookings (
            id INTEGER PRIMARY KEY,
            organiser_name TEXT NOT NULL,
            contact_email TEXT NOT NULL,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            skaters INTEGER NOT NULL,
            price_cents INTEGER NOT NULL DEFAULT 0,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            checked_in INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        41,
        "party_addons",
        """
        CREATE TABLE party_addons (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES party_bookings(id),
            kind TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 1,
            unit_price_cents INTEGER NOT NULL DEFAULT 0,
            total_cents INTEGER NOT NULL DEFAULT 0,
            ordered_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ordered',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        42,
        "proshop_items_and_sales",
        """
        CREATE TABLE proshop_items (
            id INTEGER PRIMARY KEY,
            sku TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            size_label TEXT NOT NULL DEFAULT '',
            price_cents INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL,
            stock INTEGER NOT NULL DEFAULT 0,
            reorder_level INTEGER NOT NULL DEFAULT 0,
            warranty_months INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE proshop_sales (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES proshop_items(id),
            customer_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            total_cents INTEGER NOT NULL DEFAULT 0,
            sold_at TEXT NOT NULL,
            warranty_until TEXT,
            status TEXT NOT NULL DEFAULT 'completed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        43,
        "first_aid_logs_and_supplies",
        """
        CREATE TABLE first_aid_supplies (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            unit TEXT NOT NULL DEFAULT 'each',
            stock INTEGER NOT NULL DEFAULT 0,
            reorder_level INTEGER NOT NULL DEFAULT 0,
            expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE first_aid_logs (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER,
            patient_name TEXT NOT NULL,
            treated_at TEXT NOT NULL,
            responder_name TEXT NOT NULL,
            treatment TEXT NOT NULL,
            supply_id INTEGER,
            supply_units INTEGER NOT NULL DEFAULT 0,
            follow_up_at TEXT,
            status TEXT NOT NULL DEFAULT 'treated',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
