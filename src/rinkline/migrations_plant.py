"""Plant and safety depth migrations (84-92), append-only.

Brine, ice painting, safeguarding, EV charging, solar, battery
storage, portable appliance testing, asbestos, and the chemical
store. Each entry is checksum-pinned when applied; never edit a
shipped entry, add the next version instead.
"""

from __future__ import annotations

PLANT_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        84,
        "brine",
        """
        CREATE TABLE brine_circuits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, serves TEXT NOT NULL,
            capacity_litres INTEGER NOT NULL, volume_litres INTEGER NOT NULL,
            strength_tenths_pct INTEGER NOT NULL,
            duty_temp_tenths_c INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE brine_readings (
            id INTEGER PRIMARY KEY,
            circuit_id INTEGER NOT NULL REFERENCES brine_circuits(id),
            recorded_at TEXT NOT NULL, recorded_by TEXT NOT NULL,
            strength_tenths_pct INTEGER NOT NULL,
            volume_litres INTEGER NOT NULL, temp_tenths_c INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_brine_readings_circuit
            ON brine_readings (circuit_id, recorded_at);
        CREATE TABLE brine_topups (
            id INTEGER PRIMARY KEY,
            circuit_id INTEGER NOT NULL REFERENCES brine_circuits(id),
            topped_at TEXT NOT NULL,
            glycol_litres INTEGER NOT NULL DEFAULT 0,
            water_litres INTEGER NOT NULL DEFAULT 0,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE brine_leaks (
            id INTEGER PRIMARY KEY,
            circuit_id INTEGER NOT NULL REFERENCES brine_circuits(id),
            opened_at TEXT NOT NULL, loss_litres INTEGER NOT NULL,
            suspected_area TEXT NOT NULL DEFAULT '',
            closed_at TEXT, resolution TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        85,
        "ice_painting",
        """
        CREATE TABLE paint_jobs (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            planned_at TEXT NOT NULL, coats INTEGER NOT NULL,
            paint_ordered_litres INTEGER NOT NULL,
            budget_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'planned',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE paint_layers (
            id INTEGER PRIMARY KEY,
            job_id INTEGER NOT NULL REFERENCES paint_jobs(id),
            layer TEXT NOT NULL, started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL, litres_used INTEGER NOT NULL,
            applied_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_paint_layers_job ON paint_layers (job_id, started_at);
        CREATE TABLE paint_markings (
            id INTEGER PRIMARY KEY,
            job_id INTEGER NOT NULL REFERENCES paint_jobs(id),
            marking TEXT NOT NULL, colour TEXT NOT NULL,
            width_mm INTEGER NOT NULL,
            count_painted INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE paint_stock (
            id INTEGER PRIMARY KEY,
            colour TEXT NOT NULL UNIQUE,
            litres_on_hand INTEGER NOT NULL DEFAULT 0,
            cost_per_litre_cents INTEGER NOT NULL DEFAULT 0,
            expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'usable',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        86,
        "safeguarding",
        """
        CREATE TABLE safeguarding_cases (
            id INTEGER PRIMARY KEY,
            reported_at TEXT NOT NULL, reported_by TEXT NOT NULL,
            subject_ref TEXT NOT NULL, category TEXT NOT NULL,
            severity TEXT NOT NULL,
            immediate_action TEXT NOT NULL DEFAULT '',
            referral_deadline_at TEXT, referred_at TEXT,
            outcome TEXT, closed_by TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_safeguarding_cases_status
            ON safeguarding_cases (status, referral_deadline_at);
        CREATE TABLE safeguarding_actions (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES safeguarding_cases(id),
            acted_at TEXT NOT NULL, acted_by TEXT NOT NULL,
            action TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE safeguarding_bars (
            id INTEGER PRIMARY KEY,
            person_ref TEXT NOT NULL, barred_at TEXT NOT NULL,
            reason TEXT NOT NULL, barred_by TEXT NOT NULL,
            lifted_at TEXT, lift_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'barred',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_safeguarding_bars_person
            ON safeguarding_bars (person_ref, status);
        """,
    ),
    (
        87,
        "ev_charging",
        """
        CREATE TABLE ev_chargers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, bay TEXT NOT NULL UNIQUE,
            connector TEXT NOT NULL, power_kw_tenths INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE ev_sessions (
            id INTEGER PRIMARY KEY,
            charger_id INTEGER NOT NULL REFERENCES ev_chargers(id),
            vehicle_ref TEXT NOT NULL, started_at TEXT NOT NULL,
            ended_at TEXT, meter_start_tenths INTEGER NOT NULL,
            meter_end_tenths INTEGER NOT NULL DEFAULT 0,
            tariff TEXT NOT NULL,
            energy_cents INTEGER NOT NULL DEFAULT 0,
            overstay_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'charging',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ev_sessions_charger
            ON ev_sessions (charger_id, started_at);
        CREATE TABLE ev_faults (
            id INTEGER PRIMARY KEY,
            charger_id INTEGER NOT NULL REFERENCES ev_chargers(id),
            reported_at TEXT NOT NULL, fault TEXT NOT NULL,
            cleared_at TEXT, status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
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
