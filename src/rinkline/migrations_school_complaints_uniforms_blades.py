"""School, complaint, uniform, and blade migrations (141-147), append-only.

School visits, complaints, staff uniforms, resurfacer blades,
the snow pit, spectator netting, and trophies. Each entry is
checksum-pinned when applied; never edit a shipped entry, add
the next version. Column order matches each slice's spec order.
"""

from __future__ import annotations

SCHOOL_COMPLAINTS_UNIFORMS_BLADES_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        141,
        "school_visits",
        """
        CREATE TABLE school_visits (
            id INTEGER PRIMARY KEY,
            school_name TEXT NOT NULL, contact_email TEXT NOT NULL,
            key_stage TEXT NOT NULL,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            pupils INTEGER NOT NULL, adults INTEGER NOT NULL,
            per_pupil_cents INTEGER NOT NULL,
            helmets_needed INTEGER NOT NULL DEFAULT 0,
            price_cents INTEGER NOT NULL DEFAULT 0,
            coach_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_school_visits_sheet
            ON school_visits (sheet_id, starts_at);
        CREATE TABLE school_transport (
            id INTEGER PRIMARY KEY,
            visit_id INTEGER NOT NULL REFERENCES school_visits(id),
            provider TEXT NOT NULL, seats INTEGER NOT NULL,
            arrives_at TEXT NOT NULL, departs_at TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_school_transport_visit
            ON school_transport (visit_id, arrives_at);
        CREATE TABLE school_feedback (
            id INTEGER PRIMARY KEY,
            visit_id INTEGER NOT NULL REFERENCES school_visits(id),
            submitted_at TEXT NOT NULL, teacher_name TEXT NOT NULL,
            rating INTEGER NOT NULL, pupils_attended INTEGER NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_school_feedback_visit
            ON school_feedback (visit_id, submitted_at);
        """,
    ),
    (
        142,
        "complaints_handling",
        """
        CREATE TABLE complaints (
            id INTEGER PRIMARY KEY,
            complainant_name TEXT NOT NULL, contact_email TEXT NOT NULL,
            received_at TEXT NOT NULL, category TEXT NOT NULL,
            severity TEXT NOT NULL, summary TEXT NOT NULL,
            staff_named TEXT NOT NULL DEFAULT '',
            ack_due_at TEXT, response_due_at TEXT, acknowledged_at TEXT,
            status TEXT NOT NULL DEFAULT 'received',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_complaints_status
            ON complaints (status, response_due_at);
        CREATE TABLE complaint_investigations (
            id INTEGER PRIMARY KEY,
            complaint_id INTEGER NOT NULL REFERENCES complaints(id),
            investigator_name TEXT NOT NULL,
            line_manager_name TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            findings TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_complaint_investigations_complaint
            ON complaint_investigations (complaint_id, started_at);
        CREATE TABLE complaint_resolutions (
            id INTEGER PRIMARY KEY,
            complaint_id INTEGER NOT NULL REFERENCES complaints(id),
            resolved_at TEXT NOT NULL, outcome TEXT NOT NULL,
            compensation_cents INTEGER NOT NULL DEFAULT 0,
            complainant_told_at TEXT NOT NULL,
            resolved_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_complaint_resolutions_complaint
            ON complaint_resolutions (complaint_id, resolved_at);
        """,
    ),
    (
        143,
        "staff_uniforms",
        """
        CREATE TABLE uniform_stock (
            id INTEGER PRIMARY KEY,
            item TEXT NOT NULL, size TEXT NOT NULL,
            on_hand INTEGER NOT NULL,
            reorder_at INTEGER NOT NULL DEFAULT 2,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_uniform_stock_item
            ON uniform_stock (item, size);
        CREATE TABLE uniform_issues (
            id INTEGER PRIMARY KEY,
            staff_name TEXT NOT NULL, item TEXT NOT NULL,
            size TEXT NOT NULL, issued_at TEXT NOT NULL,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'issued',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_uniform_issues_staff
            ON uniform_issues (staff_name, status);
        CREATE TABLE uniform_returns (
            id INTEGER PRIMARY KEY,
            issue_id INTEGER NOT NULL REFERENCES uniform_issues(id),
            returned_at TEXT NOT NULL, grade TEXT NOT NULL,
            refund_cents INTEGER NOT NULL DEFAULT 0,
            received_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_uniform_returns_issue
            ON uniform_returns (issue_id, returned_at);
        """,
    ),
    (
        144,
        "resurfacer_blades",
        """
        CREATE TABLE resurfacer_blades (
            id INTEGER PRIMARY KEY,
            serial TEXT NOT NULL, supplier TEXT NOT NULL,
            purchased_at TEXT NOT NULL, purchase_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_resurfacer_blades_status
            ON resurfacer_blades (status, serial);
        CREATE TABLE blade_fittings (
            id INTEGER PRIMARY KEY,
            blade_id INTEGER NOT NULL REFERENCES resurfacer_blades(id),
            machine TEXT NOT NULL, fitted_at TEXT NOT NULL,
            removed_at TEXT,
            hours_worked INTEGER NOT NULL DEFAULT 0,
            fitted_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'fitted',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_blade_fittings_machine
            ON blade_fittings (machine, status);
        CREATE TABLE blade_sharpenings (
            id INTEGER PRIMARY KEY,
            blade_id INTEGER NOT NULL REFERENCES resurfacer_blades(id),
            sharpened_at TEXT NOT NULL,
            grind_tenths_mm INTEGER NOT NULL,
            depth_after_tenths_mm INTEGER NOT NULL DEFAULT 0,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            hours_since_last INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_blade_sharpenings_blade
            ON blade_sharpenings (blade_id, sharpened_at);
        """,
    ),
    (
        145,
        "snow_pit",
        """
        CREATE TABLE snowpit_loads (
            id INTEGER PRIMARY KEY,
            dumped_at TEXT NOT NULL, machine TEXT NOT NULL,
            snow_litres INTEGER NOT NULL,
            meltwater_litres INTEGER NOT NULL,
            energy_wh INTEGER NOT NULL, dumped_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_snowpit_loads_dumped
            ON snowpit_loads (dumped_at, machine);
        CREATE TABLE snowpit_drain_checks (
            id INTEGER PRIMARY KEY,
            checked_at TEXT NOT NULL, checked_by TEXT NOT NULL,
            flow_litres_per_minute INTEGER NOT NULL,
            silt_mm INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'clear',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_snowpit_drain_checks_checked
            ON snowpit_drain_checks (checked_at, status);
        CREATE TABLE snowpit_clearings (
            id INTEGER PRIMARY KEY,
            drain_check_id INTEGER NOT NULL
                REFERENCES snowpit_drain_checks(id),
            cleared_at TEXT NOT NULL, cleared_by TEXT NOT NULL,
            silt_removed_kg INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_snowpit_clearings_check
            ON snowpit_clearings (drain_check_id, cleared_at);
        """,
    ),
    (
        146,
        "spectator_netting",
        """
        CREATE TABLE netting_sections (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL, zone TEXT NOT NULL,
            length_mm INTEGER NOT NULL, height_mm INTEGER NOT NULL,
            area_tenths_m2 INTEGER NOT NULL DEFAULT 0,
            aperture_mm INTEGER NOT NULL, installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_netting_sections_zone
            ON netting_sections (zone, status);
        CREATE TABLE netting_inspections (
            id INTEGER PRIMARY KEY,
            section_id INTEGER NOT NULL
                REFERENCES netting_sections(id),
            inspected_at TEXT NOT NULL, inspector_name TEXT NOT NULL,
            aperture_mm INTEGER NOT NULL,
            broken_strands INTEGER NOT NULL,
            fixing_broken INTEGER NOT NULL DEFAULT 0,
            result TEXT NOT NULL DEFAULT 'pass',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_netting_inspections_section
            ON netting_inspections (section_id, inspected_at);
        CREATE TABLE netting_repairs (
            id INTEGER PRIMARY KEY,
            section_id INTEGER NOT NULL
                REFERENCES netting_sections(id),
            repaired_at TEXT NOT NULL,
            area_tenths_m2 INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            repaired_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_netting_repairs_section
            ON netting_repairs (section_id, repaired_at);
        """,
    ),
    (
        147,
        "trophies_honours",
        """
        CREATE TABLE trophies (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, competition TEXT NOT NULL,
            material TEXT NOT NULL,
            insurance_value_cents INTEGER NOT NULL,
            valued_at TEXT NOT NULL, cabinet_position TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_cabinet',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_trophies_status
            ON trophies (status, name);
        CREATE TABLE trophy_winners (
            id INTEGER PRIMARY KEY,
            trophy_id INTEGER NOT NULL REFERENCES trophies(id),
            season TEXT NOT NULL, winner_name TEXT NOT NULL,
            engraved_text TEXT NOT NULL,
            engraving_cents INTEGER NOT NULL DEFAULT 0,
            won_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_trophy_winners_trophy
            ON trophy_winners (trophy_id, season);
        CREATE TABLE trophy_custody (
            id INTEGER PRIMARY KEY,
            trophy_id INTEGER NOT NULL REFERENCES trophies(id),
            holder_name TEXT NOT NULL, taken_at TEXT NOT NULL,
            return_due_at TEXT NOT NULL, returned_at TEXT,
            condition_out TEXT NOT NULL, condition_in TEXT,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_trophy_custody_trophy
            ON trophy_custody (trophy_id, status);
        """,
    ),
)
