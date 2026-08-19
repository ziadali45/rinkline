"""Foundation migrations 1-8: append-only, never edited.

Each entry is (version, name, sql). The SQL text itself is
checksum-pinned in ``schema_migrations`` when applied, so editing a
shipped entry makes existing databases refuse to open. New tables
arrive as new versions at the end; old entries are history.
"""

from __future__ import annotations

from rinkline.migrations_lockers_concessions_gift_cards import LOCKERS_CONCESSIONS_GIFT_CARDS_ROWS

# Append only: never edit or reorder an entry once it has shipped.
# Rows are (version, name, sql); the SQL text itself is checksum-pinned.
FOUNDATION_CORE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        1,
        "actors_and_audit",
        """
        CREATE TABLE actors (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            actor TEXT NOT NULL,
            command TEXT NOT NULL,
            outcome TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        "ice_sheets_and_resurfacing",
        """
        CREATE TABLE ice_sheets (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            length_m REAL NOT NULL,
            width_m REAL NOT NULL,
            current_thickness_mm REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            last_resurfaced_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE resurfacing_logs (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            operator TEXT NOT NULL,
            thickness_before_mm REAL NOT NULL,
            thickness_after_mm REAL NOT NULL,
            water_litres REAL NOT NULL,
            blade_changed INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        3,
        "sessions_and_admissions",
        """
        CREATE TABLE sessions (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            title TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            base_price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE admissions (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sessions(id),
            skater_name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'adult',
            price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'admitted',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        4,
        "skate_pairs_and_rentals",
        """
        CREATE TABLE skate_pairs (
            id INTEGER PRIMARY KEY,
            label TEXT NOT NULL UNIQUE,
            size_eu REAL NOT NULL,
            condition TEXT NOT NULL DEFAULT 'good',
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE rentals (
            id INTEGER PRIMARY KEY,
            pair_id INTEGER NOT NULL REFERENCES skate_pairs(id),
            customer_name TEXT NOT NULL,
            deposit_cents INTEGER NOT NULL,
            rented_at TEXT NOT NULL,
            due_at TEXT NOT NULL,
            returned_at TEXT,
            late_fee_cents INTEGER NOT NULL DEFAULT 0,
            damage_fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        5,
        "safety_incidents",
        """
        CREATE TABLE safety_incidents (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER REFERENCES ice_sheets(id),
            category TEXT NOT NULL,
            severity INTEGER NOT NULL,
            description TEXT NOT NULL,
            reported_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'reported',
            follow_up_required INTEGER NOT NULL DEFAULT 0,
            triaged_by TEXT,
            resolution_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        6,
        "coaches_lessons_enrolments",
        """
        CREATE TABLE coaches (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
            certified_level INTEGER NOT NULL, hourly_rate_cents INTEGER NOT NULL,
            max_students INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE lessons (
            id INTEGER PRIMARY KEY,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            title TEXT NOT NULL, level INTEGER NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            capacity INTEGER NOT NULL, price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE lesson_enrolments (
            id INTEGER PRIMARY KEY,
            lesson_id INTEGER NOT NULL REFERENCES lessons(id),
            student_name TEXT NOT NULL, current_level INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'enrolled',
            assessment_score INTEGER, promoted_to_level INTEGER,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        7,
        "leagues_teams_games",
        """
        CREATE TABLE leagues (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, division TEXT NOT NULL,
            season_starts_at TEXT NOT NULL, season_ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE teams (
            id INTEGER PRIMARY KEY,
            league_id INTEGER NOT NULL REFERENCES leagues(id),
            name TEXT NOT NULL, captain_name TEXT NOT NULL,
            roster_size INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE games (
            id INTEGER PRIMARY KEY,
            league_id INTEGER NOT NULL REFERENCES leagues(id),
            home_team_id INTEGER NOT NULL REFERENCES teams(id),
            away_team_id INTEGER NOT NULL REFERENCES teams(id),
            starts_at TEXT NOT NULL, home_goals INTEGER NOT NULL DEFAULT 0,
            away_goals INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'scheduled', forfeited_by TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        8,
        "memberships",
        """
        CREATE TABLE memberships (
            id INTEGER PRIMARY KEY, member_name TEXT NOT NULL, plan TEXT NOT NULL,
            starts_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            price_cents INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active',
            freeze_days_used INTEGER NOT NULL DEFAULT 0, frozen_until TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)

FOUNDATION_ROWS = FOUNDATION_CORE_ROWS + LOCKERS_CONCESSIONS_GIFT_CARDS_ROWS
