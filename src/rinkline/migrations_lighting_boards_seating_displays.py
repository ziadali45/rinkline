"""Lighting, boards, seating, and display migrations (66-73).

Light fittings, board panels, seat sections, displays,
vehicles, AED units, roof zones, and broadcast rights.
Append-only and checksum-pinned. Column
order matches each slice's ``Spec`` field order exactly; money is
integer cents, measurements carry their unit in the column name,
and operator-facing dates are explicit UTC timestamps.
"""

from __future__ import annotations

LIGHTING_BOARDS_SEATING_DISPLAYS_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        66,
        "light_fittings_and_tests",
        """
        CREATE TABLE light_fittings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, zone TEXT NOT NULL,
            rated_minutes INTEGER NOT NULL, installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE light_tests (
            id INTEGER PRIMARY KEY,
            fitting_id INTEGER NOT NULL REFERENCES light_fittings(id),
            kind TEXT NOT NULL, tested_at TEXT NOT NULL,
            lamp_lit INTEGER NOT NULL DEFAULT 0,
            held_minutes INTEGER NOT NULL DEFAULT 0,
            tester_name TEXT NOT NULL, remedial_due_at TEXT,
            status TEXT NOT NULL DEFAULT 'passed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_light_tests_fitting ON light_tests (fitting_id, tested_at);
        """,
    ),
    (
        67,
        "board_panels_inspections_impacts",
        """
        CREATE TABLE board_panels (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, position TEXT NOT NULL,
            material TEXT NOT NULL, height_mm INTEGER NOT NULL, latch_kind TEXT,
            installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE panel_inspections (
            id INTEGER PRIMARY KEY,
            panel_id INTEGER NOT NULL REFERENCES board_panels(id),
            inspected_at TEXT NOT NULL,
            face_score INTEGER NOT NULL, acrylic_score INTEGER NOT NULL,
            fixings_score INTEGER NOT NULL, grade INTEGER NOT NULL DEFAULT 0,
            inspector_name TEXT NOT NULL, note TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE panel_impacts (
            id INTEGER PRIMARY KEY,
            panel_id INTEGER NOT NULL REFERENCES board_panels(id),
            hit_at TEXT NOT NULL, speed_band TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'logged',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_panel_inspections_panel
            ON panel_inspections (panel_id, inspected_at);
        """,
    ),
    (
        68,
        "seat_sections_and_faults",
        """
        CREATE TABLE seat_sections (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            row_count INTEGER NOT NULL, seats_per_row INTEGER NOT NULL,
            accessible_seats INTEGER NOT NULL DEFAULT 0,
            segregated_seats INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE seat_faults (
            id INTEGER PRIMARY KEY,
            section_id INTEGER NOT NULL REFERENCES seat_sections(id),
            row_number INTEGER NOT NULL, seat_number INTEGER NOT NULL,
            kind TEXT NOT NULL, reported_at TEXT NOT NULL,
            repaired_at TEXT, repair_note TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_seat_faults_section ON seat_faults (section_id, status);
        """,
    ),
    (
        69,
        "displays_slots_and_faults",
        """
        CREATE TABLE displays (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            width_mm INTEGER NOT NULL, height_mm INTEGER NOT NULL,
            brightness_nits INTEGER NOT NULL,
            powered_from_hour INTEGER NOT NULL DEFAULT 6,
            powered_to_hour INTEGER NOT NULL DEFAULT 23,
            status TEXT NOT NULL DEFAULT 'online',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE content_slots (
            id INTEGER PRIMARY KEY,
            display_id INTEGER NOT NULL REFERENCES displays(id),
            kind TEXT NOT NULL, title TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            brightness_override_nits INTEGER,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE display_faults (
            id INTEGER PRIMARY KEY,
            display_id INTEGER NOT NULL REFERENCES displays(id),
            reported_at TEXT NOT NULL, symptom TEXT NOT NULL, restored_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_content_slots_display
            ON content_slots (display_id, starts_at);
        """,
    ),
    (
        70,
        "vehicles_and_fuel_fills",
        """
        CREATE TABLE vehicles (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            meter_kind TEXT NOT NULL, fuel_kind TEXT NOT NULL,
            tank_capacity_ml INTEGER NOT NULL DEFAULT 0,
            initial_meter INTEGER NOT NULL DEFAULT 0,
            service_interval INTEGER NOT NULL,
            last_service_meter INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE fuel_fills (
            id INTEGER PRIMARY KEY,
            vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
            filled_at TEXT NOT NULL, fuel_ml INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            meter_reading INTEGER NOT NULL,
            meter_delta INTEGER NOT NULL DEFAULT 0,
            consumption_ml_per_unit INTEGER NOT NULL DEFAULT 0,
            anomaly INTEGER NOT NULL DEFAULT 0, driver_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_fuel_fills_vehicle ON fuel_fills (vehicle_id, filled_at);
        """,
    ),
    (
        71,
        "aed_units_checks_deployments_oxygen",
        """
        CREATE TABLE aed_units (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, location TEXT NOT NULL,
            installed_at TEXT NOT NULL, pads_expire_at TEXT NOT NULL,
            battery_expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE aed_checks (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES aed_units(id),
            checked_at TEXT NOT NULL, result_detail TEXT NOT NULL,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'passed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE aed_deployments (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES aed_units(id),
            deployed_at TEXT NOT NULL, incident_reference TEXT NOT NULL,
            shocks_delivered INTEGER NOT NULL DEFAULT 0, pads_replaced_at TEXT,
            status TEXT NOT NULL DEFAULT 'deployed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE oxygen_cylinders (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, capacity_litres INTEGER NOT NULL,
            pressure_bar INTEGER NOT NULL DEFAULT 0,
            hydrostatic_test_due_at TEXT NOT NULL, location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_aed_checks_unit ON aed_checks (unit_id, checked_at);
        """,
    ),
    (
        72,
        "roof_zones_inspections_leaks",
        """
        CREATE TABLE roof_zones (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, membrane TEXT NOT NULL, fall TEXT NOT NULL,
            area_m2 INTEGER NOT NULL,
            snow_load_limit_kg_per_m2 INTEGER NOT NULL,
            gutter_interval_days INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE roof_inspections (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL REFERENCES roof_zones(id),
            inspected_at TEXT NOT NULL,
            ponding_mm INTEGER NOT NULL DEFAULT 0,
            snow_depth_mm INTEGER NOT NULL DEFAULT 0,
            snow_density TEXT NOT NULL,
            snow_load_kg_per_m2 INTEGER NOT NULL DEFAULT 0,
            gutters_clear INTEGER NOT NULL DEFAULT 1,
            defects TEXT, inspector_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE roof_leaks (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL REFERENCES roof_zones(id),
            reported_at TEXT NOT NULL, location TEXT NOT NULL,
            drips_per_minute INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL,
            made_safe_at TEXT, repaired_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_roof_leaks_zone ON roof_leaks (zone_id, reported_at);
        """,
    ),
    (
        73,
        "rights_deals_positions_streams",
        """
        CREATE TABLE rights_deals (
            id INTEGER PRIMARY KEY,
            holder_name TEXT NOT NULL, competition TEXT NOT NULL,
            territory TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            share_basis_points INTEGER NOT NULL DEFAULT 0,
            minimum_guarantee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE camera_positions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, mount TEXT NOT NULL,
            wireless INTEGER NOT NULL DEFAULT 0,
            sees_penalty_boxes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE streams (
            id INTEGER PRIMARY KEY,
            deal_id INTEGER REFERENCES rights_deals(id),
            fixture TEXT NOT NULL, competition TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, actual_end_at TEXT,
            peak_viewers INTEGER NOT NULL DEFAULT 0,
            gross_cents INTEGER NOT NULL DEFAULT 0, positions TEXT,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_streams_competition ON streams (competition, starts_at);
        """,
    ),
)
