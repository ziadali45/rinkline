"""Plant Split Rows migrations (88-92), append-only.

Split from ``migrations_plant`` so each file stays reviewable; the
SQL text moved byte-for-byte, so checksum-pinned entries
are untouched. Never edit a shipped entry, add the next
version.
"""

from __future__ import annotations

PLANT_SPLIT_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        88,
        "solar",
        """
        CREATE TABLE solar_strings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, orientation TEXT NOT NULL,
            panels INTEGER NOT NULL, capacity_kw_tenths INTEGER NOT NULL,
            installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'generating',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE solar_readings (
            id INTEGER PRIMARY KEY,
            recorded_at TEXT NOT NULL, meter_tenths INTEGER NOT NULL,
            generated_tenths INTEGER NOT NULL,
            imported_tenths INTEGER NOT NULL,
            consumed_tenths INTEGER NOT NULL,
            exported_tenths INTEGER NOT NULL,
            feed_in_cents_per_kwh INTEGER NOT NULL DEFAULT 8,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_solar_readings_at ON solar_readings (recorded_at);
        CREATE TABLE solar_inspections (
            id INTEGER PRIMARY KEY,
            string_id INTEGER NOT NULL REFERENCES solar_strings(id),
            inspected_at TEXT NOT NULL, inspector TEXT NOT NULL,
            yield_tenths INTEGER NOT NULL,
            peak_sun_hours_tenths INTEGER NOT NULL,
            finding TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        89,
        "battery_storage",
        """
        CREATE TABLE battery_units (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, chemistry TEXT NOT NULL,
            capacity_tenths INTEGER NOT NULL,
            charge_tenths INTEGER NOT NULL DEFAULT 0,
            health_pct INTEGER NOT NULL DEFAULT 100,
            throughput_tenths INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'idle',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE battery_cycles (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES battery_units(id),
            started_at TEXT NOT NULL, ended_at TEXT NOT NULL,
            energy_in_tenths INTEGER NOT NULL,
            energy_out_tenths INTEGER NOT NULL,
            saving_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE battery_dispatches (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES battery_units(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            promised_tenths INTEGER NOT NULL,
            delivered_tenths INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_battery_dispatches_unit
            ON battery_dispatches (unit_id, starts_at);
        """,
    ),
    (
        90,
        "pat_testing",
        """
        CREATE TABLE pat_appliances (
            id INTEGER PRIMARY KEY,
            asset_tag TEXT NOT NULL UNIQUE, description TEXT NOT NULL,
            location TEXT NOT NULL, appliance_class TEXT NOT NULL,
            risk_band TEXT NOT NULL, next_due_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_pat_appliances_due
            ON pat_appliances (status, next_due_at);
        CREATE TABLE pat_tests (
            id INTEGER PRIMARY KEY,
            appliance_id INTEGER NOT NULL REFERENCES pat_appliances(id),
            tested_at TEXT NOT NULL, tester TEXT NOT NULL,
            earth_milliohms INTEGER NOT NULL DEFAULT 0,
            insulation_megohms INTEGER NOT NULL,
            lead_length_m INTEGER NOT NULL DEFAULT 0,
            verdict TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_pat_tests_appliance
            ON pat_tests (appliance_id, tested_at);
        """,
    ),
    (
        91,
        "asbestos",
        """
        CREATE TABLE asbestos_materials (
            id INTEGER PRIMARY KEY,
            location TEXT NOT NULL, material_type TEXT NOT NULL,
            extent_m2_tenths INTEGER NOT NULL, condition TEXT NOT NULL,
            accessibility TEXT NOT NULL, identified_at TEXT NOT NULL,
            next_inspection_at TEXT,
            status TEXT NOT NULL DEFAULT 'managed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE asbestos_inspections (
            id INTEGER PRIMARY KEY,
            material_id INTEGER NOT NULL REFERENCES asbestos_materials(id),
            inspected_at TEXT NOT NULL, inspector TEXT NOT NULL,
            condition TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE asbestos_removals (
            id INTEGER PRIMARY KEY,
            material_id INTEGER NOT NULL REFERENCES asbestos_materials(id),
            removed_at TEXT NOT NULL, contractor_ref TEXT NOT NULL,
            waste_note_ref TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        92,
        "chemicals",
        """
        CREATE TABLE chemical_stock (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, hazard_class TEXT NOT NULL,
            zone TEXT NOT NULL,
            litres_tenths INTEGER NOT NULL DEFAULT 0,
            concentration_pct_tenths INTEGER NOT NULL,
            sds_ref TEXT NOT NULL, sds_review_at TEXT NOT NULL,
            received_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'stored',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_chemical_stock_zone
            ON chemical_stock (zone, hazard_class);
        CREATE TABLE chemical_issues (
            id INTEGER PRIMARY KEY,
            chemical_id INTEGER NOT NULL REFERENCES chemical_stock(id),
            issued_at TEXT NOT NULL, issued_to TEXT NOT NULL,
            purpose TEXT NOT NULL, litres_tenths INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE chemical_spills (
            id INTEGER PRIMARY KEY,
            chemical_id INTEGER NOT NULL REFERENCES chemical_stock(id),
            spilled_at TEXT NOT NULL, litres_tenths INTEGER NOT NULL,
            reported_by TEXT NOT NULL,
            cleanup TEXT NOT NULL DEFAULT '', closed_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
