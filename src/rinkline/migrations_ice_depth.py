"""Ice depth migrations (155-158), append-only.

Long-track speed skating, ice dance, power skating clinics, and
flood water treatment. Each entry is checksum-pinned when
applied; never edit a shipped entry, add the next version.
Column order matches each slice's spec order exactly."""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

ICE_DEPTH_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        155,
        "speed_skating",
        migration(
            table(
                "transponders",
                "code TEXT NOT NULL UNIQUE",
                "kind TEXT NOT NULL",
                "athlete_name TEXT NOT NULL",
                "battery_pct INTEGER NOT NULL DEFAULT 100",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_transponders_status", "status, code"),
            ),
            table(
                "speed_races",
                "sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id)",
                "distance_m INTEGER NOT NULL",
                "starts_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'scheduled'",
                index=("idx_speed_races_starts", "starts_at, status"),
            ),
            table(
                "lap_times",
                "race_id INTEGER NOT NULL REFERENCES speed_races(id)",
                "transponder_id INTEGER NOT NULL REFERENCES transponders(id)",
                "lap_number INTEGER NOT NULL",
                "split_ms INTEGER NOT NULL",
                "recorded_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_lap_times_race", "race_id, transponder_id, lap_number"),
            ),
        ),
    ),
    (
        156,
        "ice_dance",
        migration(
            table(
                "dance_partners",
                "skater_name TEXT NOT NULL",
                "role TEXT NOT NULL",
                "level TEXT NOT NULL",
                "height_cm INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_dance_partners_role", "role, status, level"),
            ),
            table(
                "dance_pairings",
                "lead_id INTEGER NOT NULL REFERENCES dance_partners(id)",
                "follow_id INTEGER NOT NULL REFERENCES dance_partners(id)",
                "dance TEXT NOT NULL",
                "paired_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_dance_pairings_lead", "lead_id, status"),
            ),
            table(
                "dance_tests",
                "pairing_id INTEGER NOT NULL REFERENCES dance_pairings(id)",
                "dance TEXT NOT NULL",
                "tested_at TEXT NOT NULL",
                "judge_count INTEGER NOT NULL",
                "total_marks_tenths INTEGER NOT NULL",
                "pass_bps INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_dance_tests_pairing", "pairing_id, tested_at"),
            ),
        ),
    ),
    (
        157,
        "power_skating",
        migration(
            table(
                "power_clinics",
                "sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id)",
                "coach_name TEXT NOT NULL",
                "focus TEXT NOT NULL",
                "age_band TEXT NOT NULL",
                "starts_at TEXT NOT NULL, ends_at TEXT NOT NULL",
                "coaches INTEGER NOT NULL",
                "capacity INTEGER NOT NULL DEFAULT 0",
                "price_cents INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'scheduled'",
                index=("idx_power_clinics_starts", "starts_at, status"),
            ),
            table(
                "power_enrolments",
                "clinic_id INTEGER NOT NULL REFERENCES power_clinics(id)",
                "skater_name TEXT NOT NULL",
                "paid_cents INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'enrolled'",
                index=("idx_power_enrolments_clinic", "clinic_id, status"),
            ),
            table(
                "power_assessments",
                "clinic_id INTEGER NOT NULL REFERENCES power_clinics(id)",
                "skater_name TEXT NOT NULL",
                "assessed_at TEXT NOT NULL",
                "stride_cm INTEGER NOT NULL",
                "edge_score INTEGER NOT NULL",
                "speed_tenths_kmh INTEGER NOT NULL",
                "score_bps INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_power_assessments_clinic", "clinic_id, assessed_at"),
            ),
        ),
    ),
    (
        158,
        "flood_water",
        migration(
            table(
                "water_units",
                "code TEXT NOT NULL UNIQUE",
                "kind TEXT NOT NULL",
                "capacity_litres_per_hour INTEGER NOT NULL",
                "installed_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_water_units_status", "status, kind"),
            ),
            table(
                "water_tests",
                "unit_id INTEGER NOT NULL REFERENCES water_units(id)",
                "tested_at TEXT NOT NULL",
                "hardness_ppm INTEGER NOT NULL",
                "tds_ppm INTEGER NOT NULL",
                "chlorine_tenths_ppm INTEGER NOT NULL",
                "verdict TEXT NOT NULL DEFAULT 'caution'",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_water_tests_unit", "unit_id, tested_at"),
            ),
            table(
                "water_batches",
                "unit_id INTEGER NOT NULL REFERENCES water_units(id)",
                "produced_at TEXT NOT NULL",
                "litres INTEGER NOT NULL",
                "expires_at TEXT NOT NULL",
                "used_at TEXT",
                "status TEXT NOT NULL DEFAULT 'stored'",
                index=("idx_water_batches_status", "status, expires_at"),
            ),
        ),
    ),
)
