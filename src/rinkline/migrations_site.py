"""Site and people depth migrations (93-101), append-only.

Noise, accessibility, lifts, pest control, gritting, signage,
weather, turnstiles, and music licensing. Each entry is
checksum-pinned when applied; never edit a shipped entry.
"""

from __future__ import annotations

SITE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        93,
        "noise",
        """
        CREATE TABLE noise_sources (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
            rated_tenths_db INTEGER NOT NULL, location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE noise_readings (
            id INTEGER PRIMARY KEY,
            recorded_at TEXT NOT NULL, boundary_point TEXT NOT NULL,
            level_tenths_db INTEGER NOT NULL, period TEXT NOT NULL,
            verdict TEXT NOT NULL,
            source_id INTEGER REFERENCES noise_sources(id),
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_noise_readings_at ON noise_readings (recorded_at);
        CREATE TABLE noise_complaints (
            id INTEGER PRIMARY KEY,
            received_at TEXT NOT NULL, area TEXT NOT NULL,
            description TEXT NOT NULL,
            reading_id INTEGER REFERENCES noise_readings(id),
            outcome TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        94,
        "accessibility",
        """
        CREATE TABLE access_audits (
            id INTEGER PRIMARY KEY,
            audited_at TEXT NOT NULL, report_at TEXT NOT NULL,
            auditor TEXT NOT NULL, standard TEXT NOT NULL,
            score_bps INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE access_results (
            id INTEGER PRIMARY KEY,
            audit_id INTEGER NOT NULL REFERENCES access_audits(id),
            feature TEXT NOT NULL, result TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE access_defects (
            id INTEGER PRIMARY KEY,
            audit_id INTEGER REFERENCES access_audits(id),
            feature TEXT NOT NULL, severity TEXT NOT NULL,
            opened_at TEXT NOT NULL, deadline_at TEXT NOT NULL,
            fix TEXT NOT NULL DEFAULT '', retest TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_access_defects_deadline
            ON access_defects (status, deadline_at);
        CREATE TABLE access_checks (
            id INTEGER PRIMARY KEY,
            feature TEXT NOT NULL, checked_at TEXT NOT NULL,
            checked_by TEXT NOT NULL, result TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        95,
        "lifts",
        """
        CREATE TABLE lifts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, location TEXT NOT NULL,
            rated_load_kg INTEGER NOT NULL, floors INTEGER NOT NULL,
            next_exam_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE lift_examinations (
            id INTEGER PRIMARY KEY,
            lift_id INTEGER NOT NULL REFERENCES lifts(id),
            examined_at TEXT NOT NULL, examiner TEXT NOT NULL,
            verdict TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE lift_defects (
            id INTEGER PRIMARY KEY,
            lift_id INTEGER NOT NULL REFERENCES lifts(id),
            found_at TEXT NOT NULL, category TEXT NOT NULL,
            description TEXT NOT NULL, remedy_by TEXT,
            remedied_at TEXT, status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_lift_defects_lift ON lift_defects (lift_id, status);
        CREATE TABLE lift_entrapments (
            id INTEGER PRIMARY KEY,
            lift_id INTEGER NOT NULL REFERENCES lifts(id),
            alarm_at TEXT NOT NULL, released_at TEXT NOT NULL,
            passengers INTEGER NOT NULL,
            release_minutes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        96,
        "pest_control",
        """
        CREATE TABLE pest_stations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, area TEXT NOT NULL,
            location TEXT NOT NULL, target_pest TEXT NOT NULL,
            last_checked_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE pest_visits (
            id INTEGER PRIMARY KEY,
            visited_at TEXT NOT NULL, technician TEXT NOT NULL,
            stations_checked INTEGER NOT NULL,
            stations_with_take INTEGER NOT NULL DEFAULT 0,
            take_grams INTEGER NOT NULL DEFAULT 0,
            activity_bps INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE pest_treatments (
            id INTEGER PRIMARY KEY,
            visit_id INTEGER NOT NULL REFERENCES pest_visits(id),
            treated_at TEXT NOT NULL, method TEXT NOT NULL,
            justification TEXT NOT NULL DEFAULT '',
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE pest_proofing (
            id INTEGER PRIMARY KEY,
            area TEXT NOT NULL, defect TEXT NOT NULL,
            found_at TEXT NOT NULL, deadline_at TEXT NOT NULL,
            fix TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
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
