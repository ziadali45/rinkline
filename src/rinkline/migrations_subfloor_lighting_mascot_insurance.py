"""Subfloor, lighting, mascot, and insurance migrations (159-162), append-only.

Subfloor heating loops, rink lighting, mascot appearances, and
insurance claims. Each entry is checksum-pinned when applied;
never edit a shipped entry, add the next version. Column order
matches each slice's spec order exactly.
"""

from __future__ import annotations

SUBFLOOR_LIGHTING_MASCOT_INSURANCE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        159,
        "subfloor_heating",
        """
        CREATE TABLE subfloor_loops (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            zone TEXT NOT NULL,
            glycol_pct INTEGER NOT NULL,
            flow_tenths_litres_per_minute INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_subfloor_loops_status
            ON subfloor_loops (status, zone);
        CREATE TABLE subfloor_readings (
            id INTEGER PRIMARY KEY,
            loop_id INTEGER NOT NULL REFERENCES subfloor_loops(id),
            recorded_at TEXT NOT NULL,
            supply_tenths_c INTEGER NOT NULL,
            return_tenths_c INTEGER NOT NULL,
            ground_tenths_c INTEGER NOT NULL,
            verdict TEXT NOT NULL DEFAULT 'sound',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_subfloor_readings_loop
            ON subfloor_readings (loop_id, recorded_at);
        """,
    ),
    (
        160,
        "rink_lighting",
        """
        CREATE TABLE lighting_rigs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            zone TEXT NOT NULL,
            fittings INTEGER NOT NULL,
            watts_each INTEGER NOT NULL,
            installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lighting_rigs_status
            ON lighting_rigs (status, zone);
        CREATE TABLE lighting_scenes (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            purpose TEXT NOT NULL,
            level_pct INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lighting_scenes_purpose
            ON lighting_scenes (purpose, status);
        CREATE TABLE lighting_measurements (
            id INTEGER PRIMARY KEY,
            rig_id INTEGER NOT NULL REFERENCES lighting_rigs(id),
            scene_id INTEGER NOT NULL REFERENCES lighting_scenes(id),
            measured_at TEXT NOT NULL,
            measured_lux INTEGER NOT NULL,
            verdict TEXT NOT NULL DEFAULT 'fail',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lighting_measurements_rig
            ON lighting_measurements (rig_id, measured_at);
        CREATE TABLE lighting_usage (
            id INTEGER PRIMARY KEY,
            rig_id INTEGER NOT NULL REFERENCES lighting_rigs(id),
            scene_id INTEGER NOT NULL REFERENCES lighting_scenes(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            tariff_cents_per_kwh INTEGER NOT NULL,
            watt_hours INTEGER NOT NULL DEFAULT 0,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lighting_usage_rig
            ON lighting_usage (rig_id, starts_at);
        """,
    ),
    (
        161,
        "mascot_appearances",
        """
        CREATE TABLE mascots (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            performer_name TEXT NOT NULL,
            costume_size TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mascots_status
            ON mascots (status, name);
        CREATE TABLE mascot_appearances (
            id INTEGER PRIMARY KEY,
            mascot_id INTEGER NOT NULL REFERENCES mascots(id),
            event_name TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            travel_km INTEGER NOT NULL DEFAULT 0,
            fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mascot_appearances_mascot
            ON mascot_appearances (mascot_id, starts_at);
        CREATE TABLE mascot_cleanings (
            id INTEGER PRIMARY KEY,
            mascot_id INTEGER NOT NULL REFERENCES mascots(id),
            cleaned_at TEXT NOT NULL,
            method TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mascot_cleanings_mascot
            ON mascot_cleanings (mascot_id, cleaned_at);
        """,
    ),
    (
        162,
        "insurance_claims",
        """
        CREATE TABLE insurance_policies (
            id INTEGER PRIMARY KEY,
            insurer TEXT NOT NULL,
            cover TEXT NOT NULL,
            policy_number TEXT NOT NULL UNIQUE,
            excess_cents INTEGER NOT NULL DEFAULT 0,
            limit_cents INTEGER NOT NULL,
            premium_cents INTEGER NOT NULL DEFAULT 0,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_insurance_policies_cover
            ON insurance_policies (cover, status);
        CREATE TABLE insurance_claims (
            id INTEGER PRIMARY KEY,
            policy_id INTEGER NOT NULL REFERENCES insurance_policies(id),
            incident_ref TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            reported_at TEXT NOT NULL,
            claimed_cents INTEGER NOT NULL,
            payout_cents INTEGER NOT NULL DEFAULT 0,
            rejection_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'reported',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_insurance_claims_policy
            ON insurance_claims (policy_id, reported_at);
        CREATE TABLE claim_settlements (
            id INTEGER PRIMARY KEY,
            claim_id INTEGER NOT NULL REFERENCES insurance_claims(id),
            settled_at TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_claim_settlements_claim
            ON claim_settlements (claim_id, settled_at);
        """,
    ),
)
