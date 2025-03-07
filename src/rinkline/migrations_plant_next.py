"""Plant migrations, next part (181-184), append-only.

Heat recovery, water softening, air handling, and lightning
protection. Each entry is checksum-pinned when applied; never
edit a shipped entry, add the next version. Column order matches
each slice's spec order exactly, and indexes follow the services'
lookups (readings per loop, per softener, and per air handler;
earth tests per terminal).
"""

from __future__ import annotations

PLANT_NEXT_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        181,
        "heat_recovery",
        """
        CREATE TABLE heat_recovery_loops (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            gas_cents_per_kwh INTEGER NOT NULL DEFAULT 9,
            pump_cents_per_kwh INTEGER NOT NULL DEFAULT 28,
            status TEXT NOT NULL DEFAULT 'running',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_heat_recovery_loops_status
            ON heat_recovery_loops (status, kind);
        CREATE TABLE heat_recovery_readings (
            id INTEGER PRIMARY KEY,
            loop_id INTEGER NOT NULL REFERENCES heat_recovery_loops(id),
            read_at TEXT NOT NULL,
            outlet_tenths_c INTEGER NOT NULL,
            tank_tenths_c INTEGER NOT NULL,
            captured_kwh_tenths INTEGER NOT NULL,
            pump_kwh_tenths INTEGER NOT NULL,
            counted INTEGER NOT NULL DEFAULT 0,
            net_saving_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_heat_recovery_readings_loop
            ON heat_recovery_readings (loop_id, read_at);
        CREATE TABLE tank_pasteurisations (
            id INTEGER PRIMARY KEY,
            run_at TEXT NOT NULL,
            peak_tenths_c INTEGER NOT NULL,
            held_minutes INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            operator_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_tank_pasteurisations_run
            ON tank_pasteurisations (status, run_at);
        """,
    ),
    (
        182,
        "water_softener",
        """
        CREATE TABLE water_softeners (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            resin TEXT NOT NULL,
            capacity_grams INTEGER NOT NULL,
            salt_stock_grams INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_water_softeners_status
            ON water_softeners (status, resin);
        CREATE TABLE softener_readings (
            id INTEGER PRIMARY KEY,
            softener_id INTEGER NOT NULL REFERENCES water_softeners(id),
            read_at TEXT NOT NULL,
            inlet_mg_l INTEGER NOT NULL,
            outlet_mg_l INTEGER NOT NULL,
            litres_since_regen INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_softener_readings_unit
            ON softener_readings (softener_id, read_at);
        CREATE TABLE softener_regenerations (
            id INTEGER PRIMARY KEY,
            softener_id INTEGER NOT NULL REFERENCES water_softeners(id),
            regenerated_at TEXT NOT NULL,
            salt_grams INTEGER NOT NULL,
            water_litres INTEGER NOT NULL,
            operator_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_softener_regenerations_unit
            ON softener_regenerations (softener_id, regenerated_at);
        CREATE TABLE softener_salt_deliveries (
            id INTEGER PRIMARY KEY,
            softener_id INTEGER NOT NULL REFERENCES water_softeners(id),
            delivered_at TEXT NOT NULL,
            kilograms INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_softener_salt_deliveries_unit
            ON softener_salt_deliveries (softener_id, delivered_at);
        """,
    ),
    (
        183,
        "air_handling",
        """
        CREATE TABLE air_handlers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            zone TEXT NOT NULL,
            rated_fan_watts INTEGER NOT NULL,
            clean_drop_pa INTEGER NOT NULL,
            filter_grade TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_air_handlers_zone
            ON air_handlers (status, zone);
        CREATE TABLE ahu_readings (
            id INTEGER PRIMARY KEY,
            ahu_id INTEGER NOT NULL REFERENCES air_handlers(id),
            read_at TEXT NOT NULL,
            dew_point_tenths_c INTEGER NOT NULL,
            ice_tenths_c INTEGER NOT NULL,
            drop_pa INTEGER NOT NULL,
            fan_speed_bps INTEGER NOT NULL,
            damper_bps INTEGER NOT NULL,
            co2_ppm INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ahu_readings_unit
            ON ahu_readings (ahu_id, read_at);
        CREATE TABLE ahu_filter_changes (
            id INTEGER PRIMARY KEY,
            ahu_id INTEGER NOT NULL REFERENCES air_handlers(id),
            changed_at TEXT NOT NULL,
            grade TEXT NOT NULL,
            cost_cents INTEGER NOT NULL,
            fitter_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ahu_filter_changes_unit
            ON ahu_filter_changes (ahu_id, changed_at);
        """,
    ),
    (
        184,
        "lightning",
        """
        CREATE TABLE lightning_terminals (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            roof_zone TEXT NOT NULL,
            radius_m INTEGER NOT NULL,
            strike_counter INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lightning_terminals_zone
            ON lightning_terminals (status, roof_zone);
        CREATE TABLE earth_resistance_tests (
            id INTEGER PRIMARY KEY,
            terminal_id INTEGER NOT NULL REFERENCES lightning_terminals(id),
            tested_at TEXT NOT NULL,
            resistance_tenths_ohm INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            tester_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_earth_resistance_tests_terminal
            ON earth_resistance_tests (terminal_id, tested_at);
        CREATE TABLE lightning_strikes (
            id INTEGER PRIMARY KEY,
            terminal_id INTEGER NOT NULL REFERENCES lightning_terminals(id),
            struck_at TEXT NOT NULL,
            counter_after INTEGER NOT NULL,
            surge_rating_ka INTEGER NOT NULL,
            surge_strike_ka INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lightning_strikes_terminal
            ON lightning_strikes (terminal_id, struck_at);
        CREATE TABLE lightning_repairs (
            id INTEGER PRIMARY KEY,
            terminal_id INTEGER NOT NULL REFERENCES lightning_terminals(id),
            repaired_at TEXT NOT NULL,
            work TEXT NOT NULL,
            cost_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lightning_repairs_terminal
            ON lightning_repairs (terminal_id, repaired_at);
        """,
    ),
)
