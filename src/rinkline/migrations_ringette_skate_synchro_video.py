"""Ringette, skate, synchro, and video migrations (168-172), append-only.

Ringette, skate aids, the skate exchange, synchronised skating,
and video review. Each entry is checksum-pinned when applied;
never edit a shipped entry, add the next version. Column order
matches each slice's spec order exactly, and indexes follow the
lookups the services make (games by division, allocations per aid,
listings by expiry, elements and deductions per performance,
challenges by game).
"""

from __future__ import annotations

RINGETTE_SKATE_SYNCHRO_VIDEO_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        168,
        "ringette",
        """
        CREATE TABLE ringette_teams (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            division TEXT NOT NULL,
            home_colour TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ringette_teams_division
            ON ringette_teams (division, status);
        CREATE TABLE ringette_rings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            weight_grams INTEGER NOT NULL,
            colour TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_use',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ringette_rings_status
            ON ringette_rings (status, code);
        CREATE TABLE ringette_games (
            id INTEGER PRIMARY KEY,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            division TEXT NOT NULL,
            played_at TEXT NOT NULL,
            periods INTEGER NOT NULL DEFAULT 4,
            home_goals INTEGER NOT NULL DEFAULT 0,
            away_goals INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ringette_games_division
            ON ringette_games (division, status, played_at);
        CREATE TABLE shot_clock_violations (
            id INTEGER PRIMARY KEY,
            game_id INTEGER NOT NULL REFERENCES ringette_games(id),
            team_name TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            period_number INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_shot_clock_violations_game
            ON shot_clock_violations (game_id, team_name);
        CREATE TABLE shot_clock_checks (
            id INTEGER PRIMARY KEY,
            checked_at TEXT NOT NULL,
            drift_tenths INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_shot_clock_checks_day
            ON shot_clock_checks (status, checked_at);
        """,
    ),
    (
        169,
        "skate_aids",
        """
        CREATE TABLE skate_aids (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            handle_height_cm INTEGER NOT NULL,
            max_skater_kg INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_skate_aids_status
            ON skate_aids (status, kind);
        CREATE TABLE aid_allocations (
            id INTEGER PRIMARY KEY,
            aid_id INTEGER NOT NULL REFERENCES skate_aids(id),
            session_label TEXT NOT NULL,
            skater_height_cm INTEGER NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            returned_at TEXT,
            status TEXT NOT NULL DEFAULT 'allocated',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_aid_allocations_aid
            ON aid_allocations (aid_id, status, starts_at);
        CREATE TABLE aid_cleanings (
            id INTEGER PRIMARY KEY,
            aid_id INTEGER NOT NULL REFERENCES skate_aids(id),
            cleaned_at TEXT NOT NULL,
            method TEXT NOT NULL,
            cleaner_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_aid_cleanings_aid
            ON aid_cleanings (aid_id, cleaned_at);
        CREATE TABLE aid_repairs (
            id INTEGER PRIMARY KEY,
            aid_id INTEGER NOT NULL REFERENCES skate_aids(id),
            reported_at TEXT NOT NULL,
            fault TEXT NOT NULL,
            fix TEXT NOT NULL DEFAULT '',
            cost_cents INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_aid_repairs_aid
            ON aid_repairs (aid_id, status);
        """,
    ),
    (
        170,
        "skate_exchange",
        """
        CREATE TABLE exchange_checks (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            grade TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            checker_name TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'passed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_exchange_checks_status
            ON exchange_checks (status, kind);
        CREATE TABLE exchange_listings (
            id INTEGER PRIMARY KEY,
            check_id INTEGER NOT NULL REFERENCES exchange_checks(id),
            seller_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            grade TEXT NOT NULL,
            size_label TEXT NOT NULL,
            original_cents INTEGER NOT NULL,
            asking_cents INTEGER NOT NULL,
            listed_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            sold_at TEXT,
            sale_cents INTEGER NOT NULL DEFAULT 0,
            commission_cents INTEGER NOT NULL DEFAULT 0,
            payout_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'listed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_exchange_listings_expiry
            ON exchange_listings (status, expires_at);
        """,
    ),
    (
        171,
        "synchro",
        """
        CREATE TABLE synchro_teams (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            level TEXT NOT NULL,
            roster_size INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_synchro_teams_level
            ON synchro_teams (level, status);
        CREATE TABLE synchro_performances (
            id INTEGER PRIMARY KEY,
            team_id INTEGER NOT NULL REFERENCES synchro_teams(id),
            event_label TEXT NOT NULL,
            programme TEXT NOT NULL,
            skaters_fielded INTEGER NOT NULL,
            performed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'skated',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_synchro_performances_team
            ON synchro_performances (team_id, performed_at);
        CREATE TABLE synchro_elements (
            id INTEGER PRIMARY KEY,
            performance_id INTEGER NOT NULL
                REFERENCES synchro_performances(id),
            element TEXT NOT NULL,
            base_value_tenths INTEGER NOT NULL,
            grade_tenths INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_synchro_elements_performance
            ON synchro_elements (performance_id, status);
        CREATE TABLE synchro_deductions (
            id INTEGER PRIMARY KEY,
            performance_id INTEGER NOT NULL
                REFERENCES synchro_performances(id),
            kind TEXT NOT NULL,
            tenths INTEGER NOT NULL,
            noted_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_synchro_deductions_performance
            ON synchro_deductions (performance_id, status);
        """,
    ),
    (
        172,
        "video_review",
        """
        CREATE TABLE replay_cameras (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            angle TEXT NOT NULL,
            fps INTEGER NOT NULL,
            installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_replay_cameras_status
            ON replay_cameras (status, angle);
        CREATE TABLE replay_challenges (
            id INTEGER PRIMARY KEY,
            game_label TEXT NOT NULL,
            team_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            play_at TEXT NOT NULL,
            lodged_at TEXT NOT NULL,
            decision TEXT NOT NULL DEFAULT '',
            evidence_angles INTEGER NOT NULL DEFAULT 0,
            decided_by TEXT NOT NULL DEFAULT '',
            decided_at TEXT,
            status TEXT NOT NULL DEFAULT 'lodged',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_replay_challenges_game
            ON replay_challenges (game_label, team_name, status);
        CREATE TABLE replay_exports (
            id INTEGER PRIMARY KEY,
            challenge_id INTEGER NOT NULL
                REFERENCES replay_challenges(id),
            recipient_name TEXT NOT NULL,
            purpose TEXT NOT NULL,
            exported_at TEXT NOT NULL,
            delete_by_at TEXT NOT NULL,
            deleted_at TEXT,
            status TEXT NOT NULL DEFAULT 'exported',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_replay_exports_retention
            ON replay_exports (status, delete_by_at);
        CREATE TABLE replay_camera_checks (
            id INTEGER PRIMARY KEY,
            camera_id INTEGER NOT NULL REFERENCES replay_cameras(id),
            checked_at TEXT NOT NULL,
            measured_fps INTEGER NOT NULL,
            fit INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_replay_camera_checks_camera
            ON replay_camera_checks (camera_id, checked_at);
        """,
    ),
)
