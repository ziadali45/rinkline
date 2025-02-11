"""Matchday migrations (163-167), append-only.

Cycle store, game clock, in-ice advertising, penalty box, and the
physio room: slices that were modelled before they were wired into
the registry, now given their tables. Each entry is checksum-pinned
when applied; never edit a shipped entry, add the next version.
Column order matches each slice's spec order exactly, foreign keys
name their parent table, and indexes follow the lookups the
services actually make (live permits per rack, checks per clock,
servings per box, bookings by start).
"""

from __future__ import annotations

MATCHDAY_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        163,
        "cycle_store",
        """
        CREATE TABLE cycle_racks (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_use',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_cycle_racks_status
            ON cycle_racks (status, kind);
        CREATE TABLE cycle_permits (
            id INTEGER PRIMARY KEY,
            rack_id INTEGER NOT NULL REFERENCES cycle_racks(id),
            owner_name TEXT NOT NULL,
            frame_number TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            months INTEGER NOT NULL,
            price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'live',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_cycle_permits_rack
            ON cycle_permits (rack_id, status);
        CREATE INDEX idx_cycle_permits_frame
            ON cycle_permits (frame_number, status);
        CREATE TABLE abandoned_cycles (
            id INTEGER PRIMARY KEY,
            rack_id INTEGER NOT NULL REFERENCES cycle_racks(id),
            description TEXT NOT NULL,
            noticed_at TEXT NOT NULL,
            remove_after_at TEXT NOT NULL,
            lock_cut_authorised_by TEXT NOT NULL DEFAULT '',
            removed_at TEXT,
            reclaim_until_at TEXT,
            status TEXT NOT NULL DEFAULT 'noticed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_abandoned_cycles_rack
            ON abandoned_cycles (rack_id, status);
        CREATE TABLE cycle_rack_repairs (
            id INTEGER PRIMARY KEY,
            rack_id INTEGER NOT NULL REFERENCES cycle_racks(id),
            reported_at TEXT NOT NULL,
            fault TEXT NOT NULL,
            fix TEXT NOT NULL DEFAULT '',
            cost_cents INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_cycle_rack_repairs_rack
            ON cycle_rack_repairs (rack_id, status);
        """,
    ),
    (
        164,
        "game_clock",
        """
        CREATE TABLE game_clocks (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            sheet_label TEXT NOT NULL,
            display_digits INTEGER NOT NULL DEFAULT 4,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_game_clocks_status
            ON game_clocks (status, code);
        CREATE TABLE clock_sync_checks (
            id INTEGER PRIMARY KEY,
            clock_id INTEGER NOT NULL REFERENCES game_clocks(id),
            checked_at TEXT NOT NULL,
            drift_ms INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_clock_sync_checks_clock
            ON clock_sync_checks (clock_id, checked_at);
        CREATE TABLE period_timings (
            id INTEGER PRIMARY KEY,
            clock_id INTEGER NOT NULL REFERENCES game_clocks(id),
            game_label TEXT NOT NULL,
            level TEXT NOT NULL,
            period_number INTEGER NOT NULL,
            played_seconds INTEGER NOT NULL,
            regulation_seconds INTEGER NOT NULL,
            variance_seconds INTEGER NOT NULL DEFAULT 0,
            stoppages INTEGER NOT NULL DEFAULT 0,
            stoppage_seconds INTEGER NOT NULL DEFAULT 0,
            recorded_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_period_timings_clock
            ON period_timings (clock_id, recorded_at);
        CREATE TABLE horn_tests (
            id INTEGER PRIMARY KEY,
            clock_id INTEGER NOT NULL REFERENCES game_clocks(id),
            tested_at TEXT NOT NULL,
            decibels INTEGER NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            tester_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_horn_tests_clock
            ON horn_tests (clock_id, tested_at);
        """,
    ),
    (
        165,
        "in_ice_ads",
        """
        CREATE TABLE in_ice_logos (
            id INTEGER PRIMARY KEY,
            sponsor_name TEXT NOT NULL,
            zone TEXT NOT NULL,
            area_tenths_sqm INTEGER NOT NULL,
            months INTEGER NOT NULL,
            price_cents INTEGER NOT NULL,
            build_thickness_mm INTEGER NOT NULL,
            depth_mm INTEGER NOT NULL,
            installed_at TEXT NOT NULL,
            seal_layers INTEGER NOT NULL DEFAULT 0,
            removed_at TEXT,
            removal_condition TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'installed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_in_ice_logos_zone
            ON in_ice_logos (zone, status);
        CREATE TABLE logo_seal_layers (
            id INTEGER PRIMARY KEY,
            logo_id INTEGER NOT NULL REFERENCES in_ice_logos(id),
            sealed_at TEXT NOT NULL,
            layers INTEGER NOT NULL,
            flood_litres INTEGER NOT NULL DEFAULT 0,
            operator_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_logo_seal_layers_logo
            ON logo_seal_layers (logo_id, sealed_at);
        CREATE TABLE logo_inspections (
            id INTEGER PRIMARY KEY,
            logo_id INTEGER NOT NULL REFERENCES in_ice_logos(id),
            inspected_at TEXT NOT NULL,
            clarity_pct INTEGER NOT NULL,
            inspector_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_logo_inspections_logo
            ON logo_inspections (logo_id, inspected_at);
        """,
    ),
    (
        166,
        "penalty_box",
        """
        CREATE TABLE penalty_boxes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            sheet_label TEXT NOT NULL,
            seats INTEGER NOT NULL DEFAULT 4,
            status TEXT NOT NULL DEFAULT 'in_use',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_penalty_boxes_status
            ON penalty_boxes (status, code);
        CREATE TABLE penalty_servings (
            id INTEGER PRIMARY KEY,
            box_id INTEGER NOT NULL REFERENCES penalty_boxes(id),
            player_name TEXT NOT NULL,
            team_name TEXT NOT NULL,
            offence TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            starts_at TEXT NOT NULL,
            release_due_at TEXT NOT NULL,
            released_at TEXT,
            release_reason TEXT NOT NULL DEFAULT '',
            late_seconds INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'serving',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_penalty_servings_box
            ON penalty_servings (box_id, status, release_due_at);
        CREATE TABLE penalty_clock_checks (
            id INTEGER PRIMARY KEY,
            box_id INTEGER NOT NULL REFERENCES penalty_boxes(id),
            checked_at TEXT NOT NULL,
            drift_seconds INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_penalty_clock_checks_box
            ON penalty_clock_checks (box_id, checked_at);
        """,
    ),
    (
        167,
        "physio_room",
        """
        CREATE TABLE physio_practitioners (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            registration_number TEXT NOT NULL UNIQUE,
            registration_expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_physio_practitioners_status
            ON physio_practitioners (status, name);
        CREATE TABLE physio_bookings (
            id INTEGER PRIMARY KEY,
            practitioner_id INTEGER NOT NULL
                REFERENCES physio_practitioners(id),
            patient_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            consent_recorded INTEGER NOT NULL DEFAULT 0,
            fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_physio_bookings_start
            ON physio_bookings (status, starts_at);
        CREATE TABLE physio_room_checks (
            id INTEGER PRIMARY KEY,
            checked_at TEXT NOT NULL,
            couch_paper_ok INTEGER NOT NULL DEFAULT 0,
            sharps_bin_ok INTEGER NOT NULL DEFAULT 0,
            handwash_ok INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            checker_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_physio_room_checks_day
            ON physio_room_checks (status, checked_at);
        CREATE TABLE physio_equipment (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            last_serviced_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_physio_equipment_status
            ON physio_equipment (status, code);
        """,
    ),
)
