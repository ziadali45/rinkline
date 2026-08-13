"""Rink depth migrations, final part (148-150), append-only.

Archives, mailing lists, event rigging, floor conversion, boot
drying, para sleds, and costumes. Each entry is checksum-pinned
when applied; never edit a shipped entry, add the next version.
Column order matches each slice's spec order.
"""

from __future__ import annotations

RINK_DEPTH_FINAL_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        148,
        "archives_memorabilia",
        """
        CREATE TABLE archive_items (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL, item_format TEXT NOT NULL,
            year INTEGER NOT NULL, pages INTEGER NOT NULL,
            provenance TEXT NOT NULL,
            donor_name TEXT NOT NULL DEFAULT '',
            storage_box TEXT NOT NULL,
            insurance_value_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'stored',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_items_format
            ON archive_items (item_format, status);
        CREATE TABLE archive_scans (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES archive_items(id),
            scanned_at TEXT NOT NULL, pages_scanned INTEGER NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0,
            operator_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_scans_item
            ON archive_scans (item_id, scanned_at);
        CREATE TABLE archive_storage_readings (
            id INTEGER PRIMARY KEY,
            read_at TEXT NOT NULL, store_room TEXT NOT NULL,
            temp_tenths_c INTEGER NOT NULL,
            humidity_pct INTEGER NOT NULL,
            breach TEXT NOT NULL DEFAULT 'none',
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_readings_room
            ON archive_storage_readings (store_room, read_at);
        CREATE TABLE archive_loans (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES archive_items(id),
            borrower TEXT NOT NULL, exhibition TEXT NOT NULL,
            taken_at TEXT NOT NULL, return_due_at TEXT NOT NULL,
            returned_at TEXT,
            insurance_value_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_archive_loans_item
            ON archive_loans (item_id, status);
        """,
    ),
    (
        149,
        "mailing_lists_consent",
        """
        CREATE TABLE mailing_lists (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, purpose TEXT NOT NULL,
            send_cap_per_day INTEGER NOT NULL DEFAULT 1000,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mailing_lists_status
            ON mailing_lists (status, name);
        CREATE TABLE mailing_subscribers (
            id INTEGER PRIMARY KEY,
            list_id INTEGER NOT NULL REFERENCES mailing_lists(id),
            address TEXT NOT NULL, consent_basis TEXT NOT NULL,
            consent_at TEXT NOT NULL, unsubscribed_at TEXT,
            status TEXT NOT NULL DEFAULT 'subscribed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mailing_subscribers_list
            ON mailing_subscribers (list_id, status);
        CREATE TABLE mailing_campaigns (
            id INTEGER PRIMARY KEY,
            list_id INTEGER NOT NULL REFERENCES mailing_lists(id),
            subject TEXT NOT NULL, sent_at TEXT NOT NULL,
            recipients INTEGER NOT NULL,
            bounces INTEGER NOT NULL DEFAULT 0,
            unsubscribes INTEGER NOT NULL DEFAULT 0,
            bounce_rate_bps INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'sent',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_mailing_campaigns_list
            ON mailing_campaigns (list_id, sent_at);
        """,
    ),
    (
        150,
        "event_rigging",
        """
        CREATE TABLE rigging_points (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL, location TEXT NOT NULL,
            rated_kg INTEGER NOT NULL, installed_at TEXT NOT NULL,
            inspected_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rigging_points_status
            ON rigging_points (status, code);
        CREATE TABLE rigging_loads (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES rigging_points(id),
            equipment TEXT NOT NULL, description TEXT NOT NULL,
            load_tenths_kg INTEGER NOT NULL, hung_at TEXT NOT NULL,
            struck_at TEXT, rigger_name TEXT NOT NULL,
            rigger_qualified_until TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'hung',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rigging_loads_point
            ON rigging_loads (point_id, status);
        CREATE TABLE rigging_inspections (
            id INTEGER PRIMARY KEY,
            point_id INTEGER NOT NULL REFERENCES rigging_points(id),
            inspected_at TEXT NOT NULL, inspector_name TEXT NOT NULL,
            result TEXT NOT NULL,
            defect TEXT NOT NULL DEFAULT '',
            shock_load INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_rigging_inspections_point
            ON rigging_inspections (point_id, inspected_at);
        """,
    ),
)
