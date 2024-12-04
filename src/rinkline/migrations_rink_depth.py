"""Rink depth migrations, first part (134-140), append-only.

Party host swaps and feedback follow-ups, curling stones and
sheet preparation, the concussion protocol, billets, bursaries,
tryouts, and dryland training. Each entry is checksum-pinned
when applied; never edit a shipped entry, add the next version.
Column order matches each slice's spec order.
"""

from __future__ import annotations

RINK_DEPTH_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        134,
        "party_host_swaps_feedback_followups",
        """
        CREATE TABLE party_host_swaps (
            id INTEGER PRIMARY KEY,
            host_id INTEGER NOT NULL REFERENCES party_hosts(id),
            original_name TEXT NOT NULL, replacement_name TEXT NOT NULL,
            role TEXT NOT NULL, reason TEXT NOT NULL,
            swapped_at TEXT NOT NULL, recorded_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_party_host_swaps_host
            ON party_host_swaps (host_id, swapped_at);
        CREATE TABLE party_feedback_followups (
            id INTEGER PRIMARY KEY,
            feedback_id INTEGER NOT NULL REFERENCES party_feedback(id),
            called_at TEXT NOT NULL, caller_name TEXT NOT NULL,
            outcome TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            refund_offered_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_party_followups_feedback
            ON party_feedback_followups (feedback_id, called_at);
        """,
    ),
    (
        135,
        "curling_stones_preparation",
        """
        CREATE TABLE curling_stones (
            id INTEGER PRIMARY KEY,
            set_code TEXT NOT NULL, stone_number INTEGER NOT NULL,
            handle_colour TEXT NOT NULL, weight_grams INTEGER NOT NULL,
            granite TEXT NOT NULL, value_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_use',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_curling_stones_set
            ON curling_stones (set_code, handle_colour);
        CREATE TABLE curling_pebble_runs (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            pebbled_at TEXT NOT NULL, prepared_by TEXT NOT NULL,
            purpose TEXT NOT NULL, water_ml INTEGER NOT NULL,
            water_temp_tenths_c INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_curling_pebble_sheet
            ON curling_pebble_runs (sheet_id, pebbled_at);
        CREATE TABLE curling_nipper_passes (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            pebble_run_id INTEGER NOT NULL
                REFERENCES curling_pebble_runs(id),
            nipped_at TEXT NOT NULL, operator_name TEXT NOT NULL,
            duration_seconds INTEGER NOT NULL,
            blade_depth_tenths_mm INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_curling_nipper_run
            ON curling_nipper_passes (pebble_run_id, nipped_at);
        """,
    ),
    (
        136,
        "concussion_protocol",
        """
        CREATE TABLE concussion_assessments (
            id INTEGER PRIMARY KEY,
            player_name TEXT NOT NULL, age_years INTEGER NOT NULL,
            incident_at TEXT NOT NULL, assessed_at TEXT NOT NULL,
            assessor_name TEXT NOT NULL, symptom_score INTEGER NOT NULL,
            red_flags INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_protocol',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_concussion_assessments_status
            ON concussion_assessments (status, incident_at);
        CREATE TABLE concussion_stages (
            id INTEGER PRIMARY KEY,
            assessment_id INTEGER NOT NULL
                REFERENCES concussion_assessments(id),
            stage TEXT NOT NULL, completed_at TEXT NOT NULL,
            symptom_free INTEGER NOT NULL DEFAULT 0,
            supervised_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_concussion_stages_assessment
            ON concussion_stages (assessment_id, completed_at);
        CREATE TABLE concussion_clearances (
            id INTEGER PRIMARY KEY,
            assessment_id INTEGER NOT NULL
                REFERENCES concussion_assessments(id),
            cleared_at TEXT NOT NULL, clinician_name TEXT NOT NULL,
            clinician_registration TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_concussion_clearances_assessment
            ON concussion_clearances (assessment_id, cleared_at);
        """,
    ),
    (
        137,
        "billets_host_families",
        """
        CREATE TABLE billet_families (
            id INTEGER PRIMARY KEY,
            family_name TEXT NOT NULL, contact_email TEXT NOT NULL,
            address TEXT NOT NULL, spare_bedrooms INTEGER NOT NULL,
            checked_at TEXT NOT NULL, check_reference TEXT NOT NULL,
            meal_plan TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_billet_families_status
            ON billet_families (status, family_name);
        CREATE TABLE billet_placements (
            id INTEGER PRIMARY KEY,
            family_id INTEGER NOT NULL REFERENCES billet_families(id),
            player_name TEXT NOT NULL, player_age INTEGER NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            nightly_cents INTEGER NOT NULL,
            nights INTEGER NOT NULL DEFAULT 0,
            stipend_total_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_billet_placements_family
            ON billet_placements (family_id, status);
        CREATE TABLE billet_payments (
            id INTEGER PRIMARY KEY,
            placement_id INTEGER NOT NULL
                REFERENCES billet_placements(id),
            paid_at TEXT NOT NULL, nights INTEGER NOT NULL,
            amount_cents INTEGER NOT NULL, method TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'paid',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_billet_payments_placement
            ON billet_payments (placement_id, paid_at);
        """,
    ),
    (
        138,
        "bursaries_hardship_fund",
        """
        CREATE TABLE bursary_applications (
            id INTEGER PRIMARY KEY,
            skater_name TEXT NOT NULL, season TEXT NOT NULL,
            purpose TEXT NOT NULL, cost_cents INTEGER NOT NULL,
            household_income_cents INTEGER NOT NULL,
            coach_name TEXT NOT NULL, applied_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bursary_applications_season
            ON bursary_applications (season, status);
        CREATE TABLE bursary_awards (
            id INTEGER PRIMARY KEY,
            application_id INTEGER NOT NULL
                REFERENCES bursary_applications(id),
            decided_at TEXT NOT NULL, decided_by TEXT NOT NULL,
            amount_cents INTEGER NOT NULL, instalments INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bursary_awards_application
            ON bursary_awards (application_id, decided_at);
        CREATE TABLE bursary_payments (
            id INTEGER PRIMARY KEY,
            award_id INTEGER NOT NULL REFERENCES bursary_awards(id),
            instalment_number INTEGER NOT NULL,
            paid_at TEXT NOT NULL, amount_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'paid',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_bursary_payments_award
            ON bursary_payments (award_id, instalment_number);
        """,
    ),
    (
        139,
        "tryouts_selection",
        """
        CREATE TABLE tryout_sessions (
            id INTEGER PRIMARY KEY,
            age_group TEXT NOT NULL, season TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_tryout_sessions_group
            ON tryout_sessions (age_group, season);
        CREATE TABLE tryout_evaluations (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES tryout_sessions(id),
            skater_name TEXT NOT NULL, evaluator_name TEXT NOT NULL,
            relationship TEXT NOT NULL, skating INTEGER NOT NULL,
            skills INTEGER NOT NULL, game_sense INTEGER NOT NULL,
            composite_bps INTEGER NOT NULL DEFAULT 0,
            evaluated_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_tryout_evaluations_session
            ON tryout_evaluations (session_id, skater_name);
        CREATE TABLE tryout_offers (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES tryout_sessions(id),
            skater_name TEXT NOT NULL, offered_at TEXT NOT NULL,
            expires_at TEXT,
            rank_at_offer INTEGER NOT NULL DEFAULT 0,
            composite_bps INTEGER NOT NULL DEFAULT 0,
            guardian_contacted INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'offered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_tryout_offers_session
            ON tryout_offers (session_id, status);
        """,
    ),
    (
        140,
        "dryland_training",
        """
        CREATE TABLE dryland_slots (
            id INTEGER PRIMARY KEY,
            space TEXT NOT NULL, squad_name TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            athletes INTEGER NOT NULL, coach_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_dryland_slots_space
            ON dryland_slots (space, starts_at);
        CREATE TABLE dryland_tests (
            id INTEGER PRIMARY KEY,
            athlete_name TEXT NOT NULL, age_group TEXT NOT NULL,
            test_kind TEXT NOT NULL, result INTEGER NOT NULL,
            tested_at TEXT NOT NULL, tester_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_dryland_tests_athlete
            ON dryland_tests (athlete_name, test_kind);
        CREATE TABLE dryland_blocks (
            id INTEGER PRIMARY KEY,
            squad_name TEXT NOT NULL, focus TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            weeks INTEGER NOT NULL, sessions_per_week INTEGER NOT NULL,
            planned_sessions INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'planned',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_dryland_blocks_squad
            ON dryland_blocks (squad_name, starts_at);
        """,
    ),
)
