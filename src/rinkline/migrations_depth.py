"""Depth slice migrations 57-65: officials through water outlets.

Append-only and checksum-pinned like the earlier history. Column
order matches each slice's ``Spec`` field order exactly; money is
integer cents, measurements carry their unit in the column name,
and operator-facing dates are explicit UTC timestamps.
"""

from __future__ import annotations

DEPTH_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        57,
        "officials_and_assignments",
        """
        CREATE TABLE officials (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, email TEXT NOT NULL, grade TEXT NOT NULL,
            certified_at TEXT NOT NULL, certification_expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE official_assignments (
            id INTEGER PRIMARY KEY,
            official_id INTEGER NOT NULL REFERENCES officials(id),
            fixture TEXT NOT NULL, role TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            travel_km INTEGER NOT NULL DEFAULT 0,
            is_final INTEGER NOT NULL DEFAULT 0,
            fee_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'assigned',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_official_assignments_official
            ON official_assignments (official_id, starts_at);
        """,
    ),
    (
        58,
        "dressing_rooms_and_allocations",
        """
        CREATE TABLE dressing_rooms (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            capacity INTEGER NOT NULL, showers INTEGER NOT NULL DEFAULT 0,
            step_free INTEGER NOT NULL DEFAULT 0, zone TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE room_allocations (
            id INTEGER PRIMARY KEY,
            room_id INTEGER NOT NULL REFERENCES dressing_rooms(id),
            team_name TEXT NOT NULL, contact_name TEXT NOT NULL,
            contact_email TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            occupants INTEGER NOT NULL,
            needs_step_free INTEGER NOT NULL DEFAULT 0,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            damage_cents INTEGER NOT NULL DEFAULT 0,
            refund_cents INTEGER NOT NULL DEFAULT 0,
            late_minutes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'booked',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_room_allocations_room
            ON room_allocations (room_id, starts_at);
        """,
    ),
    (
        59,
        "cameras_footage_and_faults",
        """
        CREATE TABLE cameras (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, zone TEXT NOT NULL,
            retention_days INTEGER NOT NULL,
            privacy_masked INTEGER NOT NULL DEFAULT 0, mask_note TEXT,
            installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'online',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE footage_requests (
            id INTEGER PRIMARY KEY,
            camera_id INTEGER NOT NULL REFERENCES cameras(id),
            requester_name TEXT NOT NULL, requester_email TEXT NOT NULL,
            organisation TEXT NOT NULL, legal_basis TEXT NOT NULL,
            subject_name TEXT,
            footage_from TEXT NOT NULL, footage_to TEXT NOT NULL,
            requested_at TEXT NOT NULL, decision_note TEXT, disclosed_at TEXT,
            status TEXT NOT NULL DEFAULT 'requested',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE camera_faults (
            id INTEGER PRIMARY KEY,
            camera_id INTEGER NOT NULL REFERENCES cameras(id),
            reported_at TEXT NOT NULL, symptom TEXT NOT NULL,
            severity TEXT NOT NULL, restored_at TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_footage_requests_camera
            ON footage_requests (camera_id, requested_at);
        """,
    ),
    (
        60,
        "access_credentials",
        """
        CREATE TABLE access_credentials (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            holder_name TEXT NOT NULL, holder_email TEXT NOT NULL,
            zones TEXT NOT NULL,
            issued_at TEXT NOT NULL, expires_at TEXT NOT NULL, closed_at TEXT,
            lost_fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_access_credentials_holder
            ON access_credentials (holder_email, status);
        """,
    ),
    (
        61,
        "contractors_and_work_permits",
        """
        CREATE TABLE contractors (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, contact_email TEXT NOT NULL, trade TEXT NOT NULL,
            insurance_from TEXT NOT NULL, insurance_expires_at TEXT NOT NULL,
            accreditation_expires_at TEXT NOT NULL,
            insurance_cover_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'approved',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE work_permits (
            id INTEGER PRIMARY KEY,
            contractor_id INTEGER NOT NULL REFERENCES contractors(id),
            kind TEXT NOT NULL, zone TEXT NOT NULL,
            supervisor_name TEXT NOT NULL, fire_watch_name TEXT,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            closed_at TEXT, signed_off_by TEXT,
            overrun_minutes INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_work_permits_zone ON work_permits (zone, starts_at);
        """,
    ),
    (
        62,
        "utility_meters_and_readings",
        """
        CREATE TABLE utility_meters (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, unit TEXT NOT NULL,
            multiplier INTEGER NOT NULL DEFAULT 1,
            milli_cents_per_unit INTEGER NOT NULL DEFAULT 0,
            initial_reading INTEGER NOT NULL DEFAULT 0,
            installed_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE meter_readings (
            id INTEGER PRIMARY KEY,
            meter_id INTEGER NOT NULL REFERENCES utility_meters(id),
            read_at TEXT NOT NULL, reading_value INTEGER NOT NULL,
            estimated INTEGER NOT NULL DEFAULT 0,
            consumed_units INTEGER NOT NULL DEFAULT 0,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            anomaly INTEGER NOT NULL DEFAULT 0, reader_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_meter_readings_meter ON meter_readings (meter_id, read_at);
        """,
    ),
    (
        63,
        "waste_streams_and_collections",
        """
        CREATE TABLE waste_streams (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            container_capacity_kg INTEGER NOT NULL,
            collection_interval_days INTEGER NOT NULL,
            compound_zone TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE waste_collections (
            id INTEGER PRIMARY KEY,
            stream_id INTEGER NOT NULL REFERENCES waste_streams(id),
            collected_at TEXT NOT NULL, weight_kg INTEGER NOT NULL,
            contamination_pct INTEGER NOT NULL DEFAULT 0,
            contractor_name TEXT, consignment_note TEXT,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'collected',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_waste_collections_stream
            ON waste_collections (stream_id, collected_at);
        """,
    ),
    (
        64,
        "probe_points_and_temperature_readings",
        """
        CREATE TABLE probe_points (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, location TEXT NOT NULL,
            probe_calibrated_at TEXT NOT NULL,
            calibration_interval_days INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE temperature_readings (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES probe_points(id),
            read_at TEXT NOT NULL, temp_tenths_c INTEGER NOT NULL,
            breach INTEGER NOT NULL DEFAULT 0,
            probe_overdue INTEGER NOT NULL DEFAULT 0,
            corrective_action TEXT, reader_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_temperature_readings_point
            ON temperature_readings (point_id, read_at);
        """,
    ),
    (
        65,
        "water_outlets_and_flushes",
        """
        CREATE TABLE water_outlets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, supply TEXT NOT NULL,
            location TEXT NOT NULL, flush_interval_days INTEGER NOT NULL,
            sentinel INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE outlet_flushes (
            id INTEGER PRIMARY KEY,
            outlet_id INTEGER NOT NULL REFERENCES water_outlets(id),
            flushed_at TEXT NOT NULL, duration_seconds INTEGER NOT NULL,
            temp_tenths_c INTEGER NOT NULL, flushed_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'passed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_outlet_flushes_outlet
            ON outlet_flushes (outlet_id, flushed_at);
        """,
    ),
)
