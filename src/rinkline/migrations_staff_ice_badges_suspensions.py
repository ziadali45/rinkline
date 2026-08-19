"""Staff, ice, badge, and suspension migrations (124-133), append-only.

Staff appraisals and warnings, ice hardness and temperature points,
badge awards and skill assessments, player suspensions and league
awards, locker audits and key replacements, cleaning consumables
and deep-clean tasks, party hosts and feedback, lost-property bins
and donation batches, the freeze ledger and guest-pass conversions,
and loyalty transfers and fraud holds. Each entry is
checksum-pinned when applied; never edit a shipped entry, add the
next version. Column order matches each slice's spec order.
"""

from __future__ import annotations

STAFF_ICE_BADGES_SUSPENSIONS_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        124,
        "staff_appraisals_warnings",
        """
        CREATE TABLE staff_appraisals (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            appraised_at TEXT NOT NULL, appraiser_name TEXT NOT NULL,
            rating INTEGER NOT NULL, strengths TEXT NOT NULL,
            development TEXT NOT NULL, next_review_at TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_staff_appraisals_staff
            ON staff_appraisals (staff_id, appraised_at);
        CREATE TABLE staff_warnings (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            warned_at TEXT NOT NULL, level TEXT NOT NULL,
            reason TEXT NOT NULL, issued_by TEXT NOT NULL,
            expires_at TEXT, status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_staff_warnings_staff
            ON staff_warnings (staff_id, status);
        """,
    ),
    (
        125,
        "ice_hardness_temperature_points",
        """
        CREATE TABLE surface_hardness_readings (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            measured_at TEXT NOT NULL, measured_by TEXT NOT NULL,
            hardness_shore_d INTEGER NOT NULL, location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_hardness_sheet
            ON surface_hardness_readings (sheet_id, measured_at);
        CREATE TABLE ice_temperature_points (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            measured_at TEXT NOT NULL, zone TEXT NOT NULL,
            temp_tenths_c INTEGER NOT NULL, depth_mm INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ice_temp_points_sheet
            ON ice_temperature_points (sheet_id, measured_at);
        """,
    ),
    (
        126,
        "badge_awards_skill_assessments",
        """
        CREATE TABLE badge_awards (
            id INTEGER PRIMARY KEY,
            student_name TEXT NOT NULL, level INTEGER NOT NULL,
            skill TEXT NOT NULL, awarded_at TEXT NOT NULL,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            score INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'awarded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_badge_awards_student
            ON badge_awards (student_name, level, status);
        CREATE TABLE skill_assessments (
            id INTEGER PRIMARY KEY,
            student_name TEXT NOT NULL,
            coach_id INTEGER NOT NULL REFERENCES coaches(id),
            level INTEGER NOT NULL, assessed_at TEXT NOT NULL,
            technique_score INTEGER NOT NULL,
            edges_score INTEGER NOT NULL, control_score INTEGER NOT NULL,
            result TEXT NOT NULL DEFAULT 'retry',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_skill_assessments_student
            ON skill_assessments (student_name, assessed_at);
        """,
    ),
    (
        127,
        "player_suspensions_league_awards",
        """
        CREATE TABLE player_suspensions (
            id INTEGER PRIMARY KEY,
            player_id INTEGER NOT NULL REFERENCES team_players(id),
            starts_at TEXT NOT NULL, games_banned INTEGER NOT NULL,
            reason TEXT NOT NULL, issued_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', served_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_player_suspensions_player
            ON player_suspensions (player_id, status);
        CREATE TABLE league_awards (
            id INTEGER PRIMARY KEY,
            league_id INTEGER NOT NULL REFERENCES leagues(id),
            award_kind TEXT NOT NULL, recipient_name TEXT NOT NULL,
            team_id INTEGER REFERENCES teams(id),
            awarded_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'awarded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_league_awards_league
            ON league_awards (league_id, award_kind, status);
        """,
    ),
    (
        128,
        "locker_audits_key_replacements",
        """
        CREATE TABLE locker_audits (
            id INTEGER PRIMARY KEY,
            locker_id INTEGER NOT NULL REFERENCES lockers(id),
            audited_at TEXT NOT NULL, auditor_name TEXT NOT NULL,
            contents_kind TEXT NOT NULL, hygiene TEXT NOT NULL,
            action TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_locker_audits_locker
            ON locker_audits (locker_id, audited_at);
        CREATE TABLE locker_key_replacements (
            id INTEGER PRIMARY KEY,
            locker_id INTEGER NOT NULL REFERENCES lockers(id),
            requested_at TEXT NOT NULL, reason TEXT NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'requested',
            issued_at TEXT, holder_name TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_locker_keys_locker
            ON locker_key_replacements (locker_id, status);
        """,
    ),
    (
        129,
        "cleaning_consumables_deep_clean",
        """
        CREATE TABLE cleaning_consumables (
            id INTEGER PRIMARY KEY,
            item_name TEXT NOT NULL UNIQUE, unit TEXT NOT NULL,
            stock_units INTEGER NOT NULL,
            reorder_level INTEGER NOT NULL,
            unit_cost_cents INTEGER NOT NULL, supplier TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE deep_clean_tasks (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL REFERENCES cleaning_zones(id),
            scheduled_at TEXT NOT NULL, task TEXT NOT NULL,
            estimated_minutes INTEGER NOT NULL, assigned_to TEXT,
            status TEXT NOT NULL DEFAULT 'scheduled',
            completed_at TEXT, actual_minutes INTEGER,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_deep_clean_zone
            ON deep_clean_tasks (zone_id, status, scheduled_at);
        """,
    ),
    (
        130,
        "party_hosts_feedback",
        """
        CREATE TABLE party_hosts (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES party_bookings(id),
            host_name TEXT NOT NULL, role TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'rostered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_party_hosts_booking
            ON party_hosts (booking_id, status);
        CREATE TABLE party_feedback (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES party_bookings(id),
            submitted_at TEXT NOT NULL, rating INTEGER NOT NULL,
            comment TEXT NOT NULL DEFAULT '', contact_email TEXT,
            status TEXT NOT NULL DEFAULT 'recorded', reviewed_by TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_party_feedback_booking
            ON party_feedback (booking_id, status);
        """,
    ),
    (
        131,
        "lost_storage_bins_donation_batches",
        """
        CREATE TABLE lost_storage_bins (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, location TEXT NOT NULL,
            capacity_items INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            last_audited_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE donation_batches (
            id INTEGER PRIMARY KEY,
            charity_name TEXT NOT NULL, collected_at TEXT NOT NULL,
            item_count INTEGER NOT NULL, category TEXT NOT NULL,
            receipt_ref TEXT, status TEXT NOT NULL DEFAULT 'prepared',
            prepared_by TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_donation_batches_collected
            ON donation_batches (collected_at, status);
        """,
    ),
    (
        132,
        "freeze_ledger_guest_conversions",
        """
        CREATE TABLE freeze_ledger (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            frozen_at TEXT NOT NULL, days INTEGER NOT NULL,
            previous_expires_at TEXT NOT NULL,
            new_expires_at TEXT NOT NULL, reason TEXT NOT NULL,
            recorded_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_freeze_ledger_membership
            ON freeze_ledger (membership_id, frozen_at);
        CREATE TABLE guest_pass_conversions (
            id INTEGER PRIMARY KEY,
            guest_pass_id INTEGER NOT NULL REFERENCES guest_passes(id),
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            converted_at TEXT NOT NULL,
            discount_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_guest_conversions_pass
            ON guest_pass_conversions (guest_pass_id, status);
        """,
    ),
    (
        133,
        "loyalty_transfers_holds",
        """
        CREATE TABLE loyalty_transfers (
            id INTEGER PRIMARY KEY,
            from_account_id INTEGER NOT NULL
                REFERENCES loyalty_accounts(id),
            to_account_id INTEGER NOT NULL REFERENCES loyalty_accounts(id),
            points INTEGER NOT NULL, transferred_at TEXT NOT NULL,
            reason TEXT NOT NULL, approved_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_loyalty_transfers_from
            ON loyalty_transfers (from_account_id, transferred_at);
        CREATE TABLE loyalty_holds (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES loyalty_accounts(id),
            placed_at TEXT NOT NULL, reason TEXT NOT NULL,
            points_held INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', released_at TEXT,
            placed_by TEXT NOT NULL, released_by TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_loyalty_holds_account
            ON loyalty_holds (account_id, status);
        """,
    ),
)
