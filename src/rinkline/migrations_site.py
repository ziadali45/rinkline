"""Site and people depth migrations (93-96), append-only.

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
)
