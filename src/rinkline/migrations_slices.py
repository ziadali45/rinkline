"""Slice migrations 24-29: staff, sharpening, certifications, ice
schedule, equipment, and membership history.

Same append-only rule as the earlier history: entries here are
checksum-pinned once applied and only ever grow at the end. Each
table's column order matches its ``Spec`` field order exactly; the
store refuses to open a database whose columns drift from the spec.
"""

from __future__ import annotations

SLICE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        24,
        "staff_members_and_shifts",
        """
        CREATE TABLE staff_members (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            role_title TEXT NOT NULL,
            hourly_wage_cents INTEGER NOT NULL,
            max_weekly_minutes INTEGER NOT NULL DEFAULT 2400,
            status TEXT NOT NULL DEFAULT 'active',
            hired_at TEXT NOT NULL,
            contact_email TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE staff_shifts (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            area TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled',
            clocked_in_at TEXT, clocked_out_at TEXT,
            break_minutes INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        25,
        "sharpening_orders",
        """
        CREATE TABLE sharpening_orders (
            id INTEGER PRIMARY KEY,
            customer_name TEXT NOT NULL,
            skate_type TEXT NOT NULL,
            hollow_radius_tenths_mm INTEGER NOT NULL,
            service TEXT NOT NULL,
            price_cents INTEGER NOT NULL DEFAULT 0,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            refunded_cents INTEGER NOT NULL DEFAULT 0,
            received_at TEXT NOT NULL,
            promised_at TEXT,
            ready_at TEXT, collected_at TEXT,
            status TEXT NOT NULL DEFAULT 'received',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        26,
        "coach_certifications",
        """
        CREATE TABLE coach_certifications (
            id INTEGER PRIMARY KEY,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            kind TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 0,
            certificate_number TEXT NOT NULL,
            issued_at TEXT NOT NULL,
            expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            verified_by TEXT, verified_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        27,
        "resurfacing_schedules",
        """
        CREATE TABLE resurfacing_schedules (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            planned_at TEXT NOT NULL,
            window_minutes INTEGER NOT NULL DEFAULT 30,
            reason TEXT NOT NULL DEFAULT 'routine',
            assigned_operator TEXT,
            status TEXT NOT NULL DEFAULT 'planned',
            completed_at TEXT,
            log_id INTEGER,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        28,
        "equipment_and_service",
        """
        CREATE TABLE equipment_items (
            id INTEGER PRIMARY KEY,
            asset_tag TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            location TEXT NOT NULL,
            purchase_price_cents INTEGER NOT NULL,
            purchased_at TEXT NOT NULL,
            service_interval_days INTEGER NOT NULL,
            last_serviced_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_service',
            checked_out_to TEXT, checked_out_at TEXT, due_back_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE equipment_service (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_items(id),
            serviced_at TEXT NOT NULL,
            technician TEXT NOT NULL,
            work TEXT NOT NULL,
            cost_cents INTEGER NOT NULL,
            labour_minutes INTEGER NOT NULL,
            next_due_at TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        29,
        "membership_renewals_visits_guest_passes",
        """
        CREATE TABLE membership_renewals (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            renewed_at TEXT NOT NULL,
            previous_expires_at TEXT NOT NULL,
            new_expires_at TEXT NOT NULL,
            plan TEXT NOT NULL,
            price_cents INTEGER NOT NULL,
            loyal INTEGER NOT NULL DEFAULT 0,
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE member_visits (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            visited_at TEXT NOT NULL,
            sheet_id INTEGER,
            entry_type TEXT NOT NULL DEFAULT 'skate',
            status TEXT NOT NULL DEFAULT 'recorded',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE guest_passes (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            guest_name TEXT NOT NULL,
            issued_at TEXT NOT NULL,
            expires_at TEXT,
            status TEXT NOT NULL DEFAULT 'issued',
            redeemed_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
