"""Rink depth migrations, final part (148-154), append-only.

Archives, mailing lists, event rigging, floor conversion, boot
drying, para sleds, and costumes. Each entry is checksum-pinned
when applied; never edit a shipped entry, add the next version.
Column order matches each slice's spec order.
"""

from __future__ import annotations

RINK_DEPTH_FINAL_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        148,
        "archives_memorabilia",
        """
        CREATE TABLE archive_items (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL, item_format TEXT NOT NULL,
            year INTEGER NOT NULL, pages INTEGER NOT NULL,
            provenance TEXT NOT NULL,
            donor_name TEXT NOT NULL DEFAULT '',
            storage_box TEXT NOT NULL,
            insurance_value_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'stored',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_items_format
            ON archive_items (item_format, status);
        CREATE TABLE archive_scans (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES archive_items(id),
            scanned_at TEXT NOT NULL, pages_scanned INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            operator_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_scans_item
            ON archive_scans (item_id, scanned_at);
        CREATE TABLE archive_storage_readings (
            id INTEGER PRIMARY KEY,
            read_at TEXT NOT NULL, store_room TEXT NOT NULL,
            temp_tenths_c INTEGER NOT NULL,
            humidity_pct INTEGER NOT NULL,
            breach TEXT NOT NULL DEFAULT 'none',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_readings_room
            ON archive_storage_readings (store_room, read_at);
        CREATE TABLE archive_loans (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES archive_items(id),
            borrower TEXT NOT NULL, exhibition TEXT NOT NULL,
            taken_at TEXT NOT NULL, return_due_at TEXT NOT NULL,
            returned_at TEXT,
            insurance_value_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_loans_item
            ON archive_loans (item_id, status);
        """,
    ),
    (
        149,
        "mailing_lists_consent",
        """
        CREATE TABLE mailing_lists (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, purpose TEXT NOT NULL,
            send_cap_per_day INTEGER NOT NULL DEFAULT 1000,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mailing_lists_status
            ON mailing_lists (status, name);
        CREATE TABLE mailing_subscribers (
            id INTEGER PRIMARY KEY,
            list_id INTEGER NOT NULL REFERENCES mailing_lists(id),
            address TEXT NOT NULL, consent_basis TEXT NOT NULL,
            consent_at TEXT NOT NULL, unsubscribed_at TEXT,
            status TEXT NOT NULL DEFAULT 'subscribed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mailing_subscribers_list
            ON mailing_subscribers (list_id, status);
        CREATE TABLE mailing_campaigns (
            id INTEGER PRIMARY KEY,
            list_id INTEGER NOT NULL REFERENCES mailing_lists(id),
            subject TEXT NOT NULL, sent_at TEXT NOT NULL,
            recipients INTEGER NOT NULL,
            bounces INTEGER NOT NULL DEFAULT 0,
            unsubscribes INTEGER NOT NULL DEFAULT 0,
            bounce_rate_bps INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'sent',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mailing_campaigns_list
            ON mailing_campaigns (list_id, sent_at);
        """,
    ),
    (
        150,
        "event_rigging",
        """
        CREATE TABLE rigging_points (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL, location TEXT NOT NULL,
            rated_kg INTEGER NOT NULL, installed_at TEXT NOT NULL,
            inspected_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rigging_points_status
            ON rigging_points (status, code);
        CREATE TABLE rigging_loads (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES rigging_points(id),
            equipment TEXT NOT NULL, description TEXT NOT NULL,
            load_tenths_kg INTEGER NOT NULL, hung_at TEXT NOT NULL,
            struck_at TEXT, rigger_name TEXT NOT NULL,
            rigger_qualified_until TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'hung',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rigging_loads_point
            ON rigging_loads (point_id, status);
        CREATE TABLE rigging_inspections (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES rigging_points(id),
            inspected_at TEXT NOT NULL, inspector_name TEXT NOT NULL,
            result TEXT NOT NULL,
            defect TEXT NOT NULL DEFAULT '',
            shock_load INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rigging_inspections_point
            ON rigging_inspections (point_id, inspected_at);
        """,
    ),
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
