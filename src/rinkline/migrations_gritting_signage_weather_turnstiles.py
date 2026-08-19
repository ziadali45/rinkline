"""Gritting, signage, weather, and turnstile migrations (97-101), append-only.

Gritting, signage, weather, turnstiles, and music licensing;
the SQL text is byte-for-byte the shipped entries, so
checksum-pinned entries are untouched. Never edit a shipped entry, add the next
version.
"""

from __future__ import annotations

GRITTING_SIGNAGE_WEATHER_TURNSTILES_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        97,
        "gritting",
        """
        CREATE TABLE salt_barns (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE, capacity_kg INTEGER NOT NULL,
            stock_kg INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE gritting_runs (
            id INTEGER PRIMARY KEY,
            barn_id INTEGER NOT NULL REFERENCES salt_barns(id),
            ran_at TEXT NOT NULL, route TEXT NOT NULL,
            area_m2 INTEGER NOT NULL,
            forecast_surface_tenths_c INTEGER NOT NULL,
            rate_g_per_m2 INTEGER NOT NULL,
            salt_kg INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_gritting_runs_at ON gritting_runs (ran_at);
        CREATE TABLE salt_deliveries (
            id INTEGER PRIMARY KEY,
            barn_id INTEGER NOT NULL REFERENCES salt_barns(id),
            delivered_at TEXT NOT NULL, kg INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            supplier_ref TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        98,
        "signage",
        """
        CREATE TABLE signs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            location TEXT NOT NULL, material TEXT NOT NULL,
            cap_height_mm INTEGER NOT NULL,
            viewing_distance_m INTEGER NOT NULL,
            area_m2_tenths INTEGER NOT NULL,
            last_inspected_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_place',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_signs_kind ON signs (kind, status);
        CREATE TABLE sign_inspections (
            id INTEGER PRIMARY KEY,
            sign_id INTEGER NOT NULL REFERENCES signs(id),
            inspected_at TEXT NOT NULL, inspector TEXT NOT NULL,
            condition TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        99,
        "weather",
        """
        CREATE TABLE weather_sensors (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            location TEXT NOT NULL, calibrated_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE weather_readings (
            id INTEGER PRIMARY KEY,
            sensor_id INTEGER NOT NULL REFERENCES weather_sensors(id),
            recorded_at TEXT NOT NULL, temp_tenths_c INTEGER NOT NULL,
            dew_point_tenths_c INTEGER NOT NULL,
            humidity_pct INTEGER NOT NULL,
            wind_kmh_tenths INTEGER NOT NULL DEFAULT 0,
            rain_mm_tenths INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_weather_readings_at
            ON weather_readings (recorded_at);
        """,
    ),
    (
        100,
        "turnstiles",
        """
        CREATE TABLE turnstile_lanes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, location TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE turnstile_readings (
            id INTEGER PRIMARY KEY,
            lane_id INTEGER NOT NULL REFERENCES turnstile_lanes(id),
            recorded_at TEXT NOT NULL, counter INTEGER NOT NULL,
            direction TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_turnstile_readings_lane
            ON turnstile_readings (lane_id, recorded_at);
        CREATE TABLE turnstile_alarms (
            id INTEGER PRIMARY KEY,
            lane_id INTEGER NOT NULL REFERENCES turnstile_lanes(id),
            alarmed_at TEXT NOT NULL, kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE turnstile_resets (
            id INTEGER PRIMARY KEY,
            lane_id INTEGER NOT NULL REFERENCES turnstile_lanes(id),
            reset_at TEXT NOT NULL, counter_before INTEGER NOT NULL,
            reason TEXT NOT NULL, reset_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        101,
        "music_licensing",
        """
        CREATE TABLE music_licences (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL, capacity INTEGER NOT NULL,
            fee_cents INTEGER NOT NULL, starts_at TEXT NOT NULL,
            expires_at TEXT NOT NULL, reference TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE music_playlists (
            id INTEGER PRIMARY KEY,
            licence_id INTEGER NOT NULL REFERENCES music_licences(id),
            played_at TEXT NOT NULL, session_ref TEXT NOT NULL,
            tracks INTEGER NOT NULL, minutes INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_music_playlists_at ON music_playlists (played_at);
        CREATE TABLE music_volume_readings (
            id INTEGER PRIMARY KEY,
            licence_id INTEGER NOT NULL REFERENCES music_licences(id),
            recorded_at TEXT NOT NULL, level_tenths_db INTEGER NOT NULL,
            verdict TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
