"""Clubhouse migrations (185-188), append-only.

Card terminals, towel service, the recovery room, and the boot
oven. Each entry is checksum-pinned when applied; never edit a
shipped entry, add the next version. Column order matches each
slice's spec order exactly, and indexes follow the services'
lookups (inspections per terminal, issues per towel batch,
sessions per facility, bakes per oven).
"""

from __future__ import annotations

CLUBHOUSE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        185,
        "card_terminals",
        """
        CREATE TABLE card_terminals (
            id INTEGER PRIMARY KEY,
            serial TEXT NOT NULL UNIQUE,
            location TEXT NOT NULL,
            firmware TEXT NOT NULL,
            seal_number TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_card_terminals_location
            ON card_terminals (status, location);
        CREATE TABLE terminal_inspections (
            id INTEGER PRIMARY KEY,
            terminal_id INTEGER NOT NULL REFERENCES card_terminals(id),
            inspected_at TEXT NOT NULL,
            seal_seen TEXT NOT NULL,
            firmware_seen TEXT NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            inspector_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_terminal_inspections_terminal
            ON terminal_inspections (terminal_id, inspected_at);
        CREATE TABLE terminal_settlements (
            id INTEGER PRIMARY KEY,
            terminal_id INTEGER NOT NULL REFERENCES card_terminals(id),
            settled_at TEXT NOT NULL,
            gross_cents INTEGER NOT NULL,
            refunds_cents INTEGER NOT NULL DEFAULT 0,
            fee_bps INTEGER NOT NULL DEFAULT 145,
            banked_cents INTEGER NOT NULL,
            reconciled INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_terminal_settlements_terminal
            ON terminal_settlements (terminal_id, settled_at);
        CREATE TABLE terminal_offline_sales (
            id INTEGER PRIMARY KEY,
            terminal_id INTEGER NOT NULL REFERENCES card_terminals(id),
            sold_at TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            stored_count INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'stored',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_terminal_offline_sales_terminal
            ON terminal_offline_sales (terminal_id, status);
        """,
    ),
    (
        186,
        "towel_service",
        """
        CREATE TABLE towel_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            bought INTEGER NOT NULL,
            on_hand INTEGER NOT NULL,
            washes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_towel_batches_kind
            ON towel_batches (status, kind);
        CREATE TABLE towel_issues (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES towel_batches(id),
            signed_out_to TEXT NOT NULL,
            issued INTEGER NOT NULL,
            returned INTEGER NOT NULL DEFAULT 0,
            issued_at TEXT NOT NULL,
            returned_at TEXT,
            loss_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_towel_issues_batch
            ON towel_issues (batch_id, status);
        CREATE TABLE towel_laundry_loads (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES towel_batches(id),
            washed_at TEXT NOT NULL,
            towels INTEGER NOT NULL,
            weighed_grams INTEGER NOT NULL,
            wash_tenths_c INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_towel_laundry_loads_batch
            ON towel_laundry_loads (batch_id, washed_at);
        """,
    ),
    (
        187,
        "recovery_room",
        """
        CREATE TABLE recovery_facilities (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_recovery_facilities_kind
            ON recovery_facilities (status, kind);
        CREATE TABLE recovery_sessions (
            id INTEGER PRIMARY KEY,
            facility_id INTEGER NOT NULL REFERENCES recovery_facilities(id),
            member_name TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            temp_tenths_c INTEGER NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 800,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_recovery_sessions_facility
            ON recovery_sessions (facility_id, starts_at);
        CREATE TABLE recovery_screenings (
            id INTEGER PRIMARY KEY,
            member_name TEXT NOT NULL,
            screened_at TEXT NOT NULL,
            heart INTEGER NOT NULL DEFAULT 0,
            pregnancy INTEGER NOT NULL DEFAULT 0,
            open_wounds INTEGER NOT NULL DEFAULT 0,
            alcohol INTEGER NOT NULL DEFAULT 0,
            cleared INTEGER NOT NULL DEFAULT 0,
            screener_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_recovery_screenings_member
            ON recovery_screenings (member_name, screened_at);
        CREATE TABLE plunge_water_tests (
            id INTEGER PRIMARY KEY,
            facility_id INTEGER NOT NULL REFERENCES recovery_facilities(id),
            tested_at TEXT NOT NULL,
            free_chlorine_tenths INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            tester_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_plunge_water_tests_facility
            ON plunge_water_tests (facility_id, tested_at);
        """,
    ),
    (
        188,
        "boot_oven",
        """
        CREATE TABLE boot_ovens (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            max_tenths_c INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_boot_ovens_status
            ON boot_ovens (status, code);
        CREATE TABLE boot_bakes (
            id INTEGER PRIMARY KEY,
            oven_id INTEGER NOT NULL REFERENCES boot_ovens(id),
            customer_name TEXT NOT NULL,
            material TEXT NOT NULL,
            bake_number INTEGER NOT NULL,
            temp_tenths_c INTEGER NOT NULL,
            minutes INTEGER NOT NULL,
            baked_at TEXT NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 2500,
            status TEXT NOT NULL DEFAULT 'cooling',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_boot_bakes_oven
            ON boot_bakes (oven_id, baked_at);
        CREATE TABLE boot_punches (
            id INTEGER PRIMARY KEY,
            customer_name TEXT NOT NULL,
            spot TEXT NOT NULL,
            millimetres INTEGER NOT NULL,
            pressed_at TEXT NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 1200,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_boot_punches_spot
            ON boot_punches (spot, pressed_at);
        """,
    ),
)
