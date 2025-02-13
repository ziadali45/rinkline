"""Matchday migrations, next part (173-176), append-only.

Game pucks, goal frames, doping control, and the press box.
Each entry is checksum-pinned when applied; never edit a shipped
entry, add the next version. Column order matches each slice's
spec order exactly, and indexes follow the services' lookups
(issues per batch, inspections per frame, samples per session,
accreditations per game).
"""

from __future__ import annotations

MATCHDAY_NEXT_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        173,
        "pucks",
        """
        CREATE TABLE puck_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            bought INTEGER NOT NULL,
            on_hand INTEGER NOT NULL,
            unit_price_cents INTEGER NOT NULL,
            frozen_at TEXT NOT NULL,
            refreeze_cycles INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'frozen',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_puck_batches_status
            ON puck_batches (status, kind);
        CREATE TABLE puck_freezer_checks (
            id INTEGER PRIMARY KEY,
            checked_at TEXT NOT NULL,
            temp_tenths_c INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_puck_freezer_checks_day
            ON puck_freezer_checks (status, checked_at);
        CREATE TABLE puck_issues (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES puck_batches(id),
            game_label TEXT NOT NULL,
            issued INTEGER NOT NULL,
            returned INTEGER NOT NULL DEFAULT 0,
            issued_at TEXT NOT NULL,
            returned_at TEXT,
            shortfall_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_puck_issues_batch
            ON puck_issues (batch_id, status);
        CREATE TABLE puck_culls (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES puck_batches(id),
            culled INTEGER NOT NULL,
            reason TEXT NOT NULL,
            culled_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_puck_culls_batch
            ON puck_culls (batch_id, culled_at);
        """,
    ),
    (
        174,
        "goal_frames",
        """
        CREATE TABLE goal_frames (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            sheet_label TEXT NOT NULL,
            size TEXT NOT NULL,
            mouth_area_cm2 INTEGER NOT NULL,
            net_installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goal_frames_status
            ON goal_frames (status, size);
        CREATE TABLE goal_frame_inspections (
            id INTEGER PRIMARY KEY,
            frame_id INTEGER NOT NULL REFERENCES goal_frames(id),
            inspected_at TEXT NOT NULL,
            mesh_mm INTEGER NOT NULL,
            peg_kind TEXT NOT NULL,
            padding_ok INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            inspector_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goal_frame_inspections_frame
            ON goal_frame_inspections (frame_id, inspected_at);
        CREATE TABLE goal_displacements (
            id INTEGER PRIMARY KEY,
            frame_id INTEGER NOT NULL REFERENCES goal_frames(id),
            game_label TEXT NOT NULL,
            period_number INTEGER NOT NULL,
            occurred_at TEXT NOT NULL,
            play_stopped INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goal_displacements_game
            ON goal_displacements (frame_id, game_label);
        CREATE TABLE goal_net_replacements (
            id INTEGER PRIMARY KEY,
            frame_id INTEGER NOT NULL REFERENCES goal_frames(id),
            replaced_at TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            fitter_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goal_net_replacements_frame
            ON goal_net_replacements (frame_id, replaced_at);
        """,
    ),
    (
        175,
        "antidoping",
        """
        CREATE TABLE doping_sessions (
            id INTEGER PRIMARY KEY,
            event_label TEXT NOT NULL,
            authority TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            chaperone_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_doping_sessions_start
            ON doping_sessions (status, starts_at);
        CREATE TABLE sample_kits (
            id INTEGER PRIMARY KEY,
            kit_code TEXT NOT NULL UNIQUE,
            seal_number TEXT NOT NULL,
            kind TEXT NOT NULL,
            received_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_stock',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_sample_kits_status
            ON sample_kits (status, kind);
        CREATE TABLE doping_samples (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES doping_sessions(id),
            kit_id INTEGER NOT NULL REFERENCES sample_kits(id),
            sample_code TEXT NOT NULL UNIQUE,
            notified_at TEXT NOT NULL,
            sealed_at TEXT NOT NULL,
            gap_minutes INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'sealed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_doping_samples_session
            ON doping_samples (session_id, status);
        CREATE TABLE sample_handovers (
            id INTEGER PRIMARY KEY,
            sample_id INTEGER NOT NULL REFERENCES doping_samples(id),
            courier_name TEXT NOT NULL,
            seal_number TEXT NOT NULL,
            handed_over_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_sample_handovers_sample
            ON sample_handovers (sample_id, handed_over_at);
        CREATE TABLE doping_station_checks (
            id INTEGER PRIMARY KEY,
            checked_at TEXT NOT NULL,
            private_room_ok INTEGER NOT NULL DEFAULT 0,
            sealed_drinks_ok INTEGER NOT NULL DEFAULT 0,
            forms_ok INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_doping_station_checks_day
            ON doping_station_checks (status, checked_at);
        """,
    ),
    (
        176,
        "press_box",
        """
        CREATE TABLE press_games (
            id INTEGER PRIMARY KEY,
            game_label TEXT NOT NULL UNIQUE,
            starts_at TEXT NOT NULL,
            press_capacity INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_press_games_start
            ON press_games (status, starts_at);
        CREATE TABLE press_accreditations (
            id INTEGER PRIMARY KEY,
            game_id INTEGER NOT NULL REFERENCES press_games(id),
            person_name TEXT NOT NULL,
            outlet TEXT NOT NULL,
            access TEXT NOT NULL,
            window_starts_at TEXT,
            window_ends_at TEXT,
            status TEXT NOT NULL DEFAULT 'granted',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_press_accreditations_game
            ON press_accreditations (game_id, status);
        CREATE TABLE photo_bibs (
            id INTEGER PRIMARY KEY,
            bib_number INTEGER NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'in_stock',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_photo_bibs_status
            ON photo_bibs (status, bib_number);
        CREATE TABLE bib_issues (
            id INTEGER PRIMARY KEY,
            bib_id INTEGER NOT NULL REFERENCES photo_bibs(id),
            accreditation_id INTEGER NOT NULL
                REFERENCES press_accreditations(id),
            issued_at TEXT NOT NULL,
            returned_at TEXT,
            deposit_cents INTEGER NOT NULL DEFAULT 2500,
            charged_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bib_issues_bib
            ON bib_issues (bib_id, status);
        """,
    ),
)
