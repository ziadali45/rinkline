"""Next slice migrations 53+: parking onward.

Append-only, like the earlier history: entries are checksum-pinned
once applied and only ever grow at the end. Each table's column
order matches its ``Spec`` field order exactly. Money is integer
cents, measurements carry their unit in the column name, and every
operator-facing date is an explicit UTC timestamp.
"""

from __future__ import annotations

NEXT_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        53,
        "parking_permits_and_stays",
        """
        CREATE TABLE parking_permits (
            id INTEGER PRIMARY KEY,
            plate TEXT NOT NULL,
            holder_name TEXT NOT NULL,
            holder_email TEXT NOT NULL,
            zone TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            price_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE parking_stays (
            id INTEGER PRIMARY KEY,
            permit_id INTEGER REFERENCES parking_permits(id),
            plate TEXT NOT NULL,
            zone TEXT NOT NULL,
            entered_at TEXT NOT NULL,
            exited_at TEXT,
            charge_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'parked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_parking_stays_plate ON parking_stays (plate, status);
        CREATE INDEX idx_parking_permits_plate ON parking_permits (plate, status);
        """,
    ),
    (
        54,
        "volunteers_and_assignments",
        """
        CREATE TABLE volunteers (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            duty TEXT NOT NULL,
            background_check_expires_at TEXT NOT NULL,
            induction_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE volunteer_assignments (
            id INTEGER PRIMARY KEY,
            volunteer_id INTEGER NOT NULL REFERENCES volunteers(id),
            duty TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            actual_minutes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_volunteer_assignments_vol
            ON volunteer_assignments (volunteer_id, starts_at);
        """,
    ),
    (
        55,
        "fire_assets_and_checks",
        """
        CREATE TABLE fire_assets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            location TEXT NOT NULL,
            installed_at TEXT NOT NULL,
            service_interval_days INTEGER NOT NULL,
            last_service_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE fire_checks (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES fire_assets(id),
            checked_at TEXT NOT NULL,
            reading_value REAL NOT NULL,
            result TEXT NOT NULL DEFAULT 'pass',
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_fire_checks_asset ON fire_checks (asset_id, checked_at);
        """,
    ),
    (
        56,
        "cleaning_zones_and_audits",
        """
        CREATE TABLE cleaning_zones (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            area_m2 REAL NOT NULL,
            frequency_hours INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE cleaning_audits (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL REFERENCES cleaning_zones(id),
            audited_at TEXT NOT NULL,
            auditor_name TEXT NOT NULL,
            floors_score INTEGER NOT NULL DEFAULT 0,
            toilets_score INTEGER NOT NULL DEFAULT 0,
            lockers_score INTEGER NOT NULL DEFAULT 0,
            glass_score INTEGER NOT NULL DEFAULT 0,
            total_score INTEGER NOT NULL DEFAULT 0,
            result TEXT NOT NULL DEFAULT 'pass',
            corrective_due_at TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_cleaning_audits_zone ON cleaning_audits (zone_id, audited_at);
        """,
    ),
)
