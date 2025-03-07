"""Governance migrations (189-192), append-only.

Team benches, stretchers, scouting, and disciplinary appeals.
Each entry is checksum-pinned when applied; never edit a shipped
entry, add the next version. Column order matches each slice's
spec order exactly, and indexes follow the services' lookups
(checks per bench, inspections per board, viewings and reports
per player, panels and decisions per appeal).
"""

from __future__ import annotations

GOVERNANCE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        189,
        "bench_gates",
        """
        CREATE TABLE team_benches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            side TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            bottle_slots INTEGER NOT NULL DEFAULT 25,
            last_greased_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_team_benches_side
            ON team_benches (status, side);
        CREATE TABLE bench_gate_checks (
            id INTEGER PRIMARY KEY,
            bench_id INTEGER NOT NULL REFERENCES team_benches(id),
            checked_at TEXT NOT NULL,
            throw_mm INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bench_gate_checks_bench
            ON bench_gate_checks (bench_id, checked_at);
        CREATE TABLE bench_allocations (
            id INTEGER PRIMARY KEY,
            bench_id INTEGER NOT NULL REFERENCES team_benches(id),
            game_label TEXT NOT NULL,
            roster INTEGER NOT NULL,
            bottles_present INTEGER NOT NULL,
            allocated_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bench_allocations_bench
            ON bench_allocations (bench_id, allocated_at);
        CREATE TABLE bench_repairs (
            id INTEGER PRIMARY KEY,
            bench_id INTEGER NOT NULL REFERENCES team_benches(id),
            repaired_at TEXT NOT NULL,
            work TEXT NOT NULL,
            cost_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bench_repairs_bench
            ON bench_repairs (bench_id, repaired_at);
        """,
    ),
    (
        190,
        "stretcher",
        """
        CREATE TABLE stretcher_boards (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            rated_kg INTEGER NOT NULL,
            straps INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stretcher_boards_kind
            ON stretcher_boards (status, kind);
        CREATE TABLE stretcher_inspections (
            id INTEGER PRIMARY KEY,
            board_id INTEGER NOT NULL REFERENCES stretcher_boards(id),
            inspected_at TEXT NOT NULL,
            straps_sound INTEGER NOT NULL,
            head_blocks_ok INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            inspector_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stretcher_inspections_board
            ON stretcher_inspections (board_id, inspected_at);
        CREATE TABLE stretcher_deployments (
            id INTEGER PRIMARY KEY,
            board_id INTEGER NOT NULL REFERENCES stretcher_boards(id),
            casualty_name TEXT NOT NULL,
            casualty_kg INTEGER NOT NULL,
            kit_kg INTEGER NOT NULL DEFAULT 0,
            deployed_at TEXT NOT NULL,
            contamination TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stretcher_deployments_board
            ON stretcher_deployments (board_id, deployed_at);
        CREATE TABLE extraction_drills (
            id INTEGER PRIMARY KEY,
            board_id INTEGER NOT NULL REFERENCES stretcher_boards(id),
            drilled_at TEXT NOT NULL,
            seconds INTEGER NOT NULL,
            crew TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_extraction_drills_board
            ON extraction_drills (board_id, drilled_at);
        CREATE TABLE stretcher_decontaminations (
            id INTEGER PRIMARY KEY,
            board_id INTEGER NOT NULL REFERENCES stretcher_boards(id),
            cleaned_at TEXT NOT NULL,
            agent TEXT NOT NULL,
            contact_minutes INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stretcher_decontaminations_board
            ON stretcher_decontaminations (board_id, cleaned_at);
        """,
    ),
    (
        191,
        "scouting",
        """
        CREATE TABLE scouted_players (
            id INTEGER PRIMARY KEY,
            player_name TEXT NOT NULL,
            position TEXT NOT NULL,
            birth_year INTEGER NOT NULL,
            club TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'watching',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_scouted_players_position
            ON scouted_players (status, position);
        CREATE TABLE scouting_consents (
            id INTEGER PRIMARY KEY,
            player_id INTEGER NOT NULL REFERENCES scouted_players(id),
            guardian_name TEXT NOT NULL,
            granted_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_scouting_consents_player
            ON scouting_consents (player_id, granted_at);
        CREATE TABLE scout_viewings (
            id INTEGER PRIMARY KEY,
            player_id INTEGER NOT NULL REFERENCES scouted_players(id),
            scout_name TEXT NOT NULL,
            viewed_at TEXT NOT NULL,
            game_label TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_scout_viewings_player
            ON scout_viewings (player_id, viewed_at);
        CREATE TABLE scout_reports (
            id INTEGER PRIMARY KEY,
            player_id INTEGER NOT NULL REFERENCES scouted_players(id),
            scout_name TEXT NOT NULL,
            reported_at TEXT NOT NULL,
            skating_bps INTEGER NOT NULL,
            puck_skill_bps INTEGER NOT NULL,
            hockey_sense_bps INTEGER NOT NULL,
            compete_bps INTEGER NOT NULL,
            composite_bps INTEGER NOT NULL,
            recommendation TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_scout_reports_player
            ON scout_reports (player_id, reported_at);
        CREATE TABLE scout_expenses (
            id INTEGER PRIMARY KEY,
            scout_name TEXT NOT NULL,
            trip_label TEXT NOT NULL,
            claimed_at TEXT NOT NULL,
            budget_cents INTEGER NOT NULL,
            claimed_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'claimed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_scout_expenses_scout
            ON scout_expenses (scout_name, claimed_at);
        """,
    ),
    (
        192,
        "appeals",
        """
        CREATE TABLE disciplinary_appeals (
            id INTEGER PRIMARY KEY,
            player_name TEXT NOT NULL,
            club TEXT NOT NULL,
            sanction TEXT NOT NULL,
            sanctioned_at TEXT NOT NULL,
            lodged_at TEXT NOT NULL,
            stayed INTEGER NOT NULL DEFAULT 0,
            fee_cents INTEGER NOT NULL DEFAULT 5000,
            status TEXT NOT NULL DEFAULT 'lodged',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_disciplinary_appeals_status
            ON disciplinary_appeals (status, lodged_at);
        CREATE TABLE appeal_panels (
            id INTEGER PRIMARY KEY,
            appeal_id INTEGER NOT NULL REFERENCES disciplinary_appeals(id),
            member_one TEXT NOT NULL,
            member_two TEXT NOT NULL,
            member_three TEXT NOT NULL,
            hearing_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'convened',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_appeal_panels_appeal
            ON appeal_panels (appeal_id, hearing_at);
        CREATE TABLE appeal_decisions (
            id INTEGER PRIMARY KEY,
            appeal_id INTEGER NOT NULL REFERENCES disciplinary_appeals(id),
            outcome TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            refund_cents INTEGER NOT NULL DEFAULT 0,
            reasons TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_appeal_decisions_appeal
            ON appeal_decisions (appeal_id, decided_at);
        """,
    ),
)
