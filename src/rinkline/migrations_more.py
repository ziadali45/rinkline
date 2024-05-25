"""Later slice migrations 44+: indexes, then camps through air quality.

Same append-only rule as the earlier history: entries here are
checksum-pinned once applied and only ever grow at the end. Each
table's column order matches its ``Spec`` field order exactly; the
store refuses to open a database whose columns drift from the spec.
Money is integer cents, measurements carry their unit in the column
name, and every operator-facing date is an explicit UTC timestamp.
"""

from __future__ import annotations

MORE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        44,
        "sheet_window_indexes",
        """
        CREATE INDEX idx_sessions_sheet_window
            ON sessions (sheet_id, starts_at, ends_at);
        CREATE INDEX idx_group_bookings_sheet_window
            ON group_bookings (sheet_id, starts_at, ends_at);
        CREATE INDEX idx_party_bookings_sheet_window
            ON party_bookings (sheet_id, starts_at, ends_at);
        CREATE INDEX idx_lessons_sheet_window
            ON lessons (sheet_id, starts_at, ends_at);
        CREATE INDEX idx_games_starts ON games (starts_at);
        CREATE INDEX idx_staff_shifts_starts ON staff_shifts (starts_at);
        CREATE INDEX idx_energy_readings_sheet ON energy_readings (sheet_id);
        CREATE INDEX idx_bracket_matches_slot
            ON bracket_matches (tournament_id, round_name, slot);
        """,
    ),
    (
        45,
        "camp_weeks_and_enrolments",
        """
        CREATE TABLE camp_weeks (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            title TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            price_cents INTEGER NOT NULL,
            min_age INTEGER NOT NULL DEFAULT 5,
            max_age INTEGER NOT NULL DEFAULT 16,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE camp_enrolments (
            id INTEGER PRIMARY KEY,
            camp_id INTEGER NOT NULL REFERENCES camp_weeks(id),
            skater_name TEXT NOT NULL,
            guardian_email TEXT NOT NULL,
            birth_date TEXT NOT NULL,
            sibling_ordinal INTEGER NOT NULL DEFAULT 1,
            price_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            enrolled_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'enrolled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_camp_enrolments_camp ON camp_enrolments (camp_id, status);
        """,
    ),
    (
        46,
        "ticket_orders_and_checkins",
        """
        CREATE TABLE ticket_orders (
            id INTEGER PRIMARY KEY,
            game_id INTEGER NOT NULL REFERENCES games(id),
            buyer_name TEXT NOT NULL,
            buyer_email TEXT NOT NULL,
            section TEXT NOT NULL,
            seats INTEGER NOT NULL,
            unit_price_cents INTEGER NOT NULL DEFAULT 0,
            total_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            ordered_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'reserved',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE ticket_checkins (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES ticket_orders(id),
            seats_admitted INTEGER NOT NULL,
            checked_in_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ticket_orders_game ON ticket_orders (game_id, section, status);
        """,
    ),
    (
        47,
        "payroll_runs_and_lines",
        """
        CREATE TABLE payroll_runs (
            id INTEGER PRIMARY KEY,
            period_starts_at TEXT NOT NULL, period_ends_at TEXT NOT NULL,
            total_gross_cents INTEGER NOT NULL DEFAULT 0,
            total_tax_cents INTEGER NOT NULL DEFAULT 0,
            total_net_cents INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE payroll_lines (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES payroll_runs(id),
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            regular_minutes INTEGER NOT NULL DEFAULT 0,
            overtime_minutes INTEGER NOT NULL DEFAULT 0,
            hourly_wage_cents INTEGER NOT NULL DEFAULT 0,
            gross_cents INTEGER NOT NULL DEFAULT 0,
            tax_cents INTEGER NOT NULL DEFAULT 0,
            net_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'calculated',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_payroll_lines_run ON payroll_lines (run_id, status);
        """,
    ),
    (
        48,
        "board_ads",
        """
        CREATE TABLE board_ads (
            id INTEGER PRIMARY KEY,
            board_number INTEGER NOT NULL,
            sponsor_name TEXT NOT NULL,
            contact_email TEXT NOT NULL,
            position TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            monthly_cents INTEGER NOT NULL DEFAULT 0,
            total_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'reserved',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_board_ads_board ON board_ads (board_number, starts_at, ends_at);
        """,
    ),
    (
        49,
        "gear_items_and_hires",
        """
        CREATE TABLE gear_items (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            size_label TEXT NOT NULL DEFAULT '',
            condition TEXT NOT NULL DEFAULT 'good',
            replacement_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE gear_hires (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES gear_items(id),
            customer_name TEXT NOT NULL,
            hired_at TEXT NOT NULL, due_at TEXT NOT NULL,
            returned_at TEXT,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            hire_fee_cents INTEGER NOT NULL DEFAULT 0,
            damage_fee_cents INTEGER NOT NULL DEFAULT 0,
            late_fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_gear_hires_item ON gear_hires (item_id, status);
        """,
    ),
    (
        50,
        "dropin_sessions_and_players",
        """
        CREATE TABLE dropin_sessions (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            goalie_spots INTEGER NOT NULL DEFAULT 2,
            price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE dropin_players (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES dropin_sessions(id),
            player_name TEXT NOT NULL,
            position TEXT NOT NULL DEFAULT 'skater',
            rating INTEGER NOT NULL DEFAULT 5,
            price_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            registered_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'registered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_dropin_players_session
            ON dropin_players (session_id, position, status);
        """,
    ),
    (
        51,
        "ammonia_checks_and_actions",
        """
        CREATE TABLE ammonia_checks (
            id INTEGER PRIMARY KEY,
            plant_zone TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            detector_ppm REAL NOT NULL,
            level TEXT NOT NULL DEFAULT 'normal',
            checker_name TEXT NOT NULL,
            calibration_due_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE ammonia_actions (
            id INTEGER PRIMARY KEY,
            check_id INTEGER NOT NULL REFERENCES ammonia_checks(id),
            action TEXT NOT NULL,
            acted_at TEXT NOT NULL,
            actor_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ammonia_checks_zone ON ammonia_checks (plant_zone, checked_at);
        """,
    ),
    (
        52,
        "air_readings",
        """
        CREATE TABLE air_readings (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            measured_at TEXT NOT NULL,
            co_ppm REAL NOT NULL,
            no2_ppm REAL NOT NULL,
            co2_ppm INTEGER NOT NULL,
            ventilation_on INTEGER NOT NULL DEFAULT 0,
            level TEXT NOT NULL DEFAULT 'ok',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_air_readings_sheet ON air_readings (sheet_id, measured_at);
        """,
    ),
)
