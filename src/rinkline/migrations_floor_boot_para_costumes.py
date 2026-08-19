"""Floor, boot, para sled, and costume migrations (151-154), append-only.

Floor conversion, boot drying, para sleds, and costumes;
the SQL text is byte-for-byte the shipped entries, so
checksum-pinned entries are untouched. Never edit a shipped entry, add the next
version.
"""

from __future__ import annotations

FLOOR_BOOT_PARA_COSTUMES_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        151,
        "floor_conversion",
        """
        CREATE TABLE floor_conversions (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            event_kind TEXT NOT NULL, starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL, crew_size INTEGER NOT NULL,
            panels INTEGER NOT NULL DEFAULT 0,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'planned',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_floor_conversions_sheet
            ON floor_conversions (sheet_id, status);
        CREATE TABLE conversion_thickness_checks (
            id INTEGER PRIMARY KEY,
            conversion_id INTEGER NOT NULL
                REFERENCES floor_conversions(id),
            checked_at TEXT NOT NULL, thickness_mm INTEGER NOT NULL,
            checked_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_conversion_checks_conversion
            ON conversion_thickness_checks (conversion_id, checked_at);
        CREATE TABLE conversion_refreezes (
            id INTEGER PRIMARY KEY,
            conversion_id INTEGER NOT NULL
                REFERENCES floor_conversions(id),
            flooded_at TEXT NOT NULL, thickness_mm INTEGER NOT NULL,
            water_litres INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_conversion_refreezes_conversion
            ON conversion_refreezes (conversion_id, flooded_at);
        """,
    ),
    (
        152,
        "boot_drying_racks",
        """
        CREATE TABLE boot_drying_racks (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL, location TEXT NOT NULL,
            capacity_pairs INTEGER NOT NULL,
            installed_at TEXT NOT NULL, disinfected_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_boot_drying_racks_status
            ON boot_drying_racks (status, code);
        CREATE TABLE boot_drying_cycles (
            id INTEGER PRIMARY KEY,
            rack_id INTEGER NOT NULL
                REFERENCES boot_drying_racks(id),
            started_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            pairs INTEGER NOT NULL, wh_per_pair INTEGER NOT NULL,
            energy_wh INTEGER NOT NULL DEFAULT 0,
            loaded_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_boot_drying_cycles_rack
            ON boot_drying_cycles (rack_id, started_at);
        CREATE TABLE boot_rack_disinfections (
            id INTEGER PRIMARY KEY,
            rack_id INTEGER NOT NULL
                REFERENCES boot_drying_racks(id),
            disinfected_at TEXT NOT NULL, chemical TEXT NOT NULL,
            cleaned_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_boot_disinfections_rack
            ON boot_rack_disinfections (rack_id, disinfected_at);
        """,
    ),
    (
        153,
        "para_sleds",
        """
        CREATE TABLE para_sleds (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL, frame_material TEXT NOT NULL,
            bucket_width_mm INTEGER NOT NULL,
            blade_spacing_mm INTEGER NOT NULL,
            acquired_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_para_sleds_status
            ON para_sleds (status, code);
        CREATE TABLE sled_fittings (
            id INTEGER PRIMARY KEY,
            sled_id INTEGER NOT NULL REFERENCES para_sleds(id),
            athlete_name TEXT NOT NULL, hip_width_mm INTEGER NOT NULL,
            clearance_mm INTEGER NOT NULL DEFAULT 0,
            fitted_at TEXT NOT NULL, fitted_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'fitted',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_sled_fittings_sled
            ON sled_fittings (sled_id, status);
        CREATE TABLE sled_inspections (
            id INTEGER PRIMARY KEY,
            sled_id INTEGER NOT NULL REFERENCES para_sleds(id),
            inspected_at TEXT NOT NULL, inspector_name TEXT NOT NULL,
            result TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_sled_inspections_sled
            ON sled_inspections (sled_id, inspected_at);
        """,
    ),
    (
        154,
        "costumes_hire",
        """
        CREATE TABLE costumes (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, chest_cm INTEGER NOT NULL,
            waist_cm INTEGER NOT NULL,
            seam_allowance_cm INTEGER NOT NULL,
            beaded INTEGER NOT NULL DEFAULT 0,
            nightly_cents INTEGER NOT NULL,
            replacement_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_costumes_status
            ON costumes (status, name);
        CREATE TABLE costume_hires (
            id INTEGER PRIMARY KEY,
            costume_id INTEGER NOT NULL REFERENCES costumes(id),
            skater_name TEXT NOT NULL, starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            nights INTEGER NOT NULL DEFAULT 0,
            hire_cents INTEGER NOT NULL DEFAULT 0,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            condition_out TEXT NOT NULL, condition_in TEXT,
            returned_at TEXT,
            status TEXT NOT NULL DEFAULT 'hired',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_costume_hires_costume
            ON costume_hires (costume_id, status);
        CREATE TABLE costume_alterations (
            id INTEGER PRIMARY KEY,
            costume_id INTEGER NOT NULL REFERENCES costumes(id),
            altered_at TEXT NOT NULL, direction TEXT NOT NULL,
            seam_cm INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            tailor_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_costume_alterations_costume
            ON costume_alterations (costume_id, altered_at);
        CREATE TABLE costume_cleanings (
            id INTEGER PRIMARY KEY,
            costume_id INTEGER NOT NULL REFERENCES costumes(id),
            cleaned_at TEXT NOT NULL, method TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_costume_cleanings_costume
            ON costume_cleanings (costume_id, cleaned_at);
        """,
    ),
)
