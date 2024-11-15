"""Core-slice depth migrations (114-123), append-only.

Second-wave tables for the founding slices: incident witnesses and
corrective actions, member cards and transfers, rental damage and
pair service, resurfacer blades and operator endorsements, session
staffing and waitlists, certificate documents and verification
checks, equipment warranties and disposals, blade measurements and
sharpening rework, thickness surveys and edge work, maintenance
parts and preventive schedules. Each entry is checksum-pinned when
applied; never edit a shipped entry, add the next version. Column
order in every table matches the slice's spec order, which the
store pins against the live schema at startup.
"""

from __future__ import annotations

CORE_DEPTH_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        114,
        "incident_witnesses_actions",
        """
        CREATE TABLE incident_witnesses (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES safety_incidents(id),
            witness_name TEXT NOT NULL, contact_email TEXT,
            statement TEXT NOT NULL, taken_at TEXT NOT NULL,
            taken_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_incident_witnesses_incident
            ON incident_witnesses (incident_id, status);
        CREATE TABLE incident_actions (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES safety_incidents(id),
            title TEXT NOT NULL, owner_name TEXT NOT NULL,
            due_at TEXT NOT NULL, priority TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'open',
            completed_at TEXT, verified_by TEXT,
            evidence TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_incident_actions_due
            ON incident_actions (status, due_at);
        """,
    ),
    (
        115,
        "member_cards_transfers",
        """
        CREATE TABLE member_cards (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            card_number TEXT NOT NULL UNIQUE, issued_at TEXT NOT NULL,
            expires_at TEXT, reason TEXT NOT NULL DEFAULT 'first',
            fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active', replaced_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_member_cards_membership
            ON member_cards (membership_id, status);
        CREATE TABLE membership_transfers (
            id INTEGER PRIMARY KEY,
            membership_id INTEGER NOT NULL REFERENCES memberships(id),
            from_name TEXT NOT NULL, to_name TEXT NOT NULL,
            transferred_at TEXT NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL, approved_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_membership_transfers_membership
            ON membership_transfers (membership_id, transferred_at);
        """,
    ),
    (
        116,
        "rental_damage_pair_service",
        """
        CREATE TABLE rental_damage_reports (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            damage_kind TEXT NOT NULL, severity INTEGER NOT NULL,
            assessed_cents INTEGER NOT NULL, reported_at TEXT NOT NULL,
            reported_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'assessed', settled_at TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rental_damage_rental
            ON rental_damage_reports (rental_id, status);
        CREATE TABLE skate_pair_service (
            id INTEGER PRIMARY KEY,
            pair_id INTEGER NOT NULL REFERENCES skate_pairs(id),
            serviced_at TEXT NOT NULL, work TEXT NOT NULL,
            technician TEXT NOT NULL, cost_cents INTEGER NOT NULL,
            next_due_at TEXT, status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_skate_pair_service_pair
            ON skate_pair_service (pair_id, serviced_at);
        """,
    ),
    (
        117,
        "blade_changes_endorsements",
        """
        CREATE TABLE blade_changes (
            id INTEGER PRIMARY KEY,
            machine_name TEXT NOT NULL, blade_serial TEXT NOT NULL,
            changed_at TEXT NOT NULL, changed_by TEXT NOT NULL,
            reason TEXT NOT NULL,
            edge_angle_tenths_deg INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'fitted', removed_at TEXT,
            passes INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_blade_changes_machine
            ON blade_changes (machine_name, status);
        CREATE TABLE operator_endorsements (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            machine_kind TEXT NOT NULL, endorsed_at TEXT NOT NULL,
            expires_at TEXT, assessor_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_endorsements_staff
            ON operator_endorsements (staff_id, machine_kind, status);
        """,
    ),
    (
        118,
        "session_staffing_waitlist",
        """
        CREATE TABLE session_staffing (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sessions(id),
            staff_name TEXT NOT NULL, role TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'rostered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_session_staffing_session
            ON session_staffing (session_id, status);
        CREATE TABLE session_waitlist (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sessions(id),
            skater_name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'adult',
            joined_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting',
            offer_expires_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_session_waitlist_session
            ON session_waitlist (session_id, status, joined_at);
        """,
    ),
    (
        119,
        "certificate_documents_checks",
        """
        CREATE TABLE certificate_documents (
            id INTEGER PRIMARY KEY,
            certificate_id INTEGER NOT NULL
                REFERENCES coach_certifications(id),
            document_kind TEXT NOT NULL, reference TEXT NOT NULL,
            received_at TEXT NOT NULL, received_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'filed',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_certificate_documents_cert
            ON certificate_documents (certificate_id, status);
        CREATE TABLE certificate_verification_checks (
            id INTEGER PRIMARY KEY,
            certificate_id INTEGER NOT NULL
                REFERENCES coach_certifications(id),
            checked_at TEXT NOT NULL, checker_name TEXT NOT NULL,
            method TEXT NOT NULL, outcome TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_certificate_checks_cert
            ON certificate_verification_checks (certificate_id, checked_at);
        """,
    ),
    (
        120,
        "equipment_warranties_disposals",
        """
        CREATE TABLE equipment_warranties (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_items(id),
            supplier TEXT NOT NULL, starts_at TEXT NOT NULL,
            expires_at TEXT NOT NULL, coverage TEXT NOT NULL,
            claim_limit_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_equipment_warranties_item
            ON equipment_warranties (equipment_id, status);
        CREATE TABLE equipment_disposals (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment_items(id),
            disposed_at TEXT NOT NULL, method TEXT NOT NULL,
            proceeds_cents INTEGER NOT NULL DEFAULT 0,
            approved_by TEXT NOT NULL, buyer_name TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_equipment_disposals_item
            ON equipment_disposals (equipment_id, disposed_at);
        """,
    ),
    (
        121,
        "blade_measurements_rework",
        """
        CREATE TABLE blade_measurements (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES sharpening_orders(id),
            measured_at TEXT NOT NULL, measured_by TEXT NOT NULL,
            hollow_radius_tenths_mm INTEGER NOT NULL,
            edge_angle_tenths_deg INTEGER NOT NULL,
            level_error_tenths_mm INTEGER NOT NULL DEFAULT 0,
            result TEXT NOT NULL DEFAULT 'pass',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_blade_measurements_order
            ON blade_measurements (order_id, measured_at);
        CREATE TABLE sharpening_rework (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES sharpening_orders(id),
            reported_at TEXT NOT NULL, reason TEXT NOT NULL,
            redo_due_at TEXT, status TEXT NOT NULL DEFAULT 'open',
            completed_at TEXT, charge_cents INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_sharpening_rework_order
            ON sharpening_rework (order_id, status);
        """,
    ),
    (
        122,
        "thickness_surveys_edge_work",
        """
        CREATE TABLE thickness_surveys (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            surveyed_at TEXT NOT NULL, surveyor_name TEXT NOT NULL,
            grid_points INTEGER NOT NULL,
            min_thickness_tenths_mm INTEGER NOT NULL,
            max_thickness_tenths_mm INTEGER NOT NULL,
            mean_thickness_tenths_mm INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_thickness_surveys_sheet
            ON thickness_surveys (sheet_id, surveyed_at);
        CREATE TABLE edge_work_logs (
            id INTEGER PRIMARY KEY,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            worked_at TEXT NOT NULL, operator_name TEXT NOT NULL,
            edge TEXT NOT NULL, minutes INTEGER NOT NULL,
            water_litres_tenths INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_edge_work_sheet
            ON edge_work_logs (sheet_id, worked_at);
        """,
    ),
    (
        123,
        "maintenance_parts_preventive",
        """
        CREATE TABLE maintenance_parts (
            id INTEGER PRIMARY KEY,
            task_id INTEGER NOT NULL REFERENCES maintenance_tasks(id),
            part_name TEXT NOT NULL, quantity INTEGER NOT NULL,
            unit_cost_cents INTEGER NOT NULL, supplier TEXT,
            fitted_at TEXT, status TEXT NOT NULL DEFAULT 'ordered',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_maintenance_parts_task
            ON maintenance_parts (task_id, status);
        CREATE TABLE preventive_schedules (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL, area TEXT NOT NULL,
            interval_days INTEGER NOT NULL, next_due_at TEXT NOT NULL,
            last_done_at TEXT, estimated_minutes INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', assigned_to TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_preventive_due
            ON preventive_schedules (status, next_due_at);
        """,
    ),
)
