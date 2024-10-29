"""Renewal depth migrations (102+), append-only.

Second-wave tables for slices that already exist: track-level
music reporting first, then the same treatment for the other
site and plant slices. Each entry is checksum-pinned when
applied; never edit a shipped entry, add the next version.
Column order in every table matches the slice's spec order,
which the store pins against the live schema at startup.
"""

from __future__ import annotations

RENEWAL_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        102,
        "music_track_reports",
        """
        CREATE TABLE music_track_reports (
            id INTEGER PRIMARY KEY,
            licence_id INTEGER NOT NULL REFERENCES music_licences(id),
            playlist_id INTEGER NOT NULL REFERENCES music_playlists(id),
            title TEXT NOT NULL, artist TEXT NOT NULL, isrc TEXT,
            seconds INTEGER NOT NULL, played_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_music_tracks_played
            ON music_track_reports (played_at, licence_id);
        CREATE INDEX idx_music_tracks_playlist
            ON music_track_reports (playlist_id, status);
        """,
    ),
    (
        103,
        "noise_mitigations",
        """
        CREATE TABLE noise_mitigations (
            id INTEGER PRIMARY KEY,
            source_id INTEGER NOT NULL REFERENCES noise_sources(id),
            kind TEXT NOT NULL, planned_at TEXT NOT NULL,
            due_at TEXT NOT NULL, cost_cents INTEGER NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'planned',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_noise_mitigations_due
            ON noise_mitigations (status, due_at);
        """,
    ),
    (
        104,
        "solar_cleanings",
        """
        CREATE TABLE solar_cleanings (
            id INTEGER PRIMARY KEY,
            string_id INTEGER NOT NULL REFERENCES solar_strings(id),
            cleaned_at TEXT NOT NULL, method TEXT NOT NULL,
            soiling_pct_before INTEGER NOT NULL,
            soiling_pct_after INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            cleaned_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_solar_cleanings_string
            ON solar_cleanings (string_id, cleaned_at);
        """,
    ),
    (
        105,
        "weather_forecasts_alerts",
        """
        CREATE TABLE weather_forecasts (
            id INTEGER PRIMARY KEY,
            issued_at TEXT NOT NULL, valid_at TEXT NOT NULL,
            temp_tenths_c INTEGER NOT NULL,
            rain_mm_tenths INTEGER NOT NULL DEFAULT 0,
            wind_kmh_tenths INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_weather_forecasts_valid
            ON weather_forecasts (valid_at);
        CREATE TABLE weather_alerts (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL, severity TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            message TEXT NOT NULL,
            acknowledged_by TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_weather_alerts_window
            ON weather_alerts (status, starts_at);
        """,
    ),
    (
        106,
        "gritting_calibrations",
        """
        CREATE TABLE gritting_calibrations (
            id INTEGER PRIMARY KEY,
            spreader_code TEXT NOT NULL, calibrated_at TEXT NOT NULL,
            target_g_per_m2 INTEGER NOT NULL,
            measured_g_per_m2 INTEGER NOT NULL,
            verdict TEXT NOT NULL, calibrated_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_gritting_calibrations_spreader
            ON gritting_calibrations (spreader_code, calibrated_at);
        """,
    ),
    (
        107,
        "turnstile_closures",
        """
        CREATE TABLE turnstile_closures (
            id INTEGER PRIMARY KEY,
            lane_id INTEGER NOT NULL REFERENCES turnstile_lanes(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            reason TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_turnstile_closures_lane
            ON turnstile_closures (lane_id, starts_at);
        """,
    ),
    (
        108,
        "sign_orders",
        """
        CREATE TABLE sign_orders (
            id INTEGER PRIMARY KEY,
            sign_id INTEGER NOT NULL REFERENCES signs(id),
            ordered_at TEXT NOT NULL, supplier TEXT NOT NULL,
            quoted_cents INTEGER NOT NULL, due_at TEXT NOT NULL,
            received_at TEXT,
            status TEXT NOT NULL DEFAULT 'ordered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_sign_orders_sign
            ON sign_orders (sign_id, status);
        """,
    ),
    (
        109,
        "pat_repairs",
        """
        CREATE TABLE pat_repairs (
            id INTEGER PRIMARY KEY,
            appliance_id INTEGER NOT NULL REFERENCES pat_appliances(id),
            opened_at TEXT NOT NULL, fault TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            repaired_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_pat_repairs_appliance
            ON pat_repairs (appliance_id, status);
        """,
    ),
    (
        110,
        "pest_station_readings",
        """
        CREATE TABLE pest_station_readings (
            id INTEGER PRIMARY KEY,
            station_id INTEGER NOT NULL REFERENCES pest_stations(id),
            visit_id INTEGER NOT NULL REFERENCES pest_visits(id),
            read_at TEXT NOT NULL,
            take_grams INTEGER NOT NULL DEFAULT 0,
            bait_remaining_pct INTEGER NOT NULL DEFAULT 100,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_pest_readings_station
            ON pest_station_readings (station_id, read_at);
        """,
    ),
    (
        111,
        "lift_drills",
        """
        CREATE TABLE lift_drills (
            id INTEGER PRIMARY KEY,
            lift_id INTEGER NOT NULL REFERENCES lifts(id),
            drilled_at TEXT NOT NULL, scenario TEXT NOT NULL,
            alarm_at TEXT NOT NULL, released_at TEXT NOT NULL,
            crew INTEGER NOT NULL,
            release_minutes INTEGER NOT NULL DEFAULT 0,
            verdict TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lift_drills_lift
            ON lift_drills (lift_id, drilled_at);
        """,
    ),
    (
        112,
        "access_adjustments",
        """
        CREATE TABLE access_adjustments (
            id INTEGER PRIMARY KEY,
            requested_at TEXT NOT NULL, category TEXT NOT NULL,
            detail TEXT NOT NULL, needed_by TEXT NOT NULL,
            fulfilled_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_access_adjustments_due
            ON access_adjustments (status, needed_by);
        """,
    ),
    (
        113,
        "carbon_accounting",
        """
        CREATE TABLE emission_factors (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, scope TEXT NOT NULL,
            source TEXT NOT NULL, unit TEXT NOT NULL,
            grams_co2e_per_unit INTEGER NOT NULL,
            valid_from TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE emission_entries (
            id INTEGER PRIMARY KEY,
            factor_id INTEGER NOT NULL REFERENCES emission_factors(id),
            period_start TEXT NOT NULL, period_end TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            grams_co2e INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_emission_entries_period
            ON emission_entries (period_start, factor_id);
        CREATE TABLE carbon_offsets (
            id INTEGER PRIMARY KEY,
            provider TEXT NOT NULL, certificate_ref TEXT NOT NULL,
            kg INTEGER NOT NULL, cost_cents INTEGER NOT NULL DEFAULT 0,
            retired_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'retired',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
