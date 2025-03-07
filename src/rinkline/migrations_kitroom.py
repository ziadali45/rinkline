"""Kit-room migrations (177-180), append-only.

Goalie kit, team sticks, rental helmets, and the ice edger.
Each entry is checksum-pinned when applied; never edit a shipped
entry, add the next version. Column order matches each slice's
spec order exactly, and indexes follow the services' lookups
(loans per kit, issues per stock, hires per helmet, runs per
edger).
"""

from __future__ import annotations

KITROOM_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        177,
        "goalie_kit",
        """
        CREATE TABLE goalie_kit_items (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            piece TEXT NOT NULL,
            size_label TEXT NOT NULL,
            pad_length_mm INTEGER NOT NULL DEFAULT 0,
            manufactured_at TEXT,
            deposit_cents INTEGER NOT NULL,
            available_from TEXT,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goalie_kit_items_status
            ON goalie_kit_items (status, piece);
        CREATE TABLE goalie_kit_loans (
            id INTEGER PRIMARY KEY,
            kit_id INTEGER NOT NULL REFERENCES goalie_kit_items(id),
            borrower_name TEXT NOT NULL,
            ankle_knee_mm INTEGER NOT NULL,
            loaned_at TEXT NOT NULL,
            due_at TEXT NOT NULL,
            returned_at TEXT,
            deposit_held_cents INTEGER NOT NULL DEFAULT 0,
            damage_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goalie_kit_loans_kit
            ON goalie_kit_loans (kit_id, status);
        CREATE TABLE goalie_kit_damage (
            id INTEGER PRIMARY KEY,
            loan_id INTEGER NOT NULL REFERENCES goalie_kit_loans(id),
            kind TEXT NOT NULL,
            charge_cents INTEGER NOT NULL,
            found_at TEXT NOT NULL,
            waived INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_goalie_kit_damage_loan
            ON goalie_kit_damage (loan_id, status);
        """,
    ),
    (
        178,
        "stick_room",
        """
        CREATE TABLE stick_stock (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            hand TEXT NOT NULL,
            curve TEXT NOT NULL,
            lie INTEGER NOT NULL,
            rated_flex INTEGER NOT NULL,
            length_mm INTEGER NOT NULL,
            bought INTEGER NOT NULL,
            on_hand INTEGER NOT NULL,
            unit_price_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_stock',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stick_stock_curve
            ON stick_stock (status, curve);
        CREATE TABLE stick_issues (
            id INTEGER PRIMARY KEY,
            stock_id INTEGER NOT NULL REFERENCES stick_stock(id),
            player_name TEXT NOT NULL,
            weight_grams INTEGER NOT NULL,
            cut_mm INTEGER NOT NULL DEFAULT 0,
            effective_flex INTEGER NOT NULL,
            issued_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_play',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stick_issues_stock
            ON stick_issues (stock_id, status);
        CREATE TABLE stick_breakages (
            id INTEGER PRIMARY KEY,
            issue_id INTEGER NOT NULL REFERENCES stick_issues(id),
            spot TEXT NOT NULL,
            broken_at TEXT NOT NULL,
            warranty INTEGER NOT NULL DEFAULT 0,
            credit_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_stick_breakages_issue
            ON stick_breakages (issue_id, status);
        """,
    ),
    (
        179,
        "helmet_hire",
        """
        CREATE TABLE hire_helmets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            shell_size TEXT NOT NULL,
            manufactured_at TEXT NOT NULL,
            liner_washes INTEGER NOT NULL DEFAULT 0,
            hires INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_hire_helmets_size
            ON hire_helmets (status, shell_size);
        CREATE TABLE helmet_hires (
            id INTEGER PRIMARY KEY,
            helmet_id INTEGER NOT NULL REFERENCES hire_helmets(id),
            hirer_name TEXT NOT NULL,
            head_mm INTEGER NOT NULL,
            hired_at TEXT NOT NULL,
            returned_at TEXT,
            fee_cents INTEGER NOT NULL DEFAULT 500,
            impact INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'out',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_helmet_hires_helmet
            ON helmet_hires (helmet_id, status);
        CREATE TABLE helmet_liner_washes (
            id INTEGER PRIMARY KEY,
            helmet_id INTEGER NOT NULL REFERENCES hire_helmets(id),
            washed_at TEXT NOT NULL,
            liner_replaced INTEGER NOT NULL DEFAULT 0,
            washer_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_helmet_liner_washes_helmet
            ON helmet_liner_washes (helmet_id, washed_at);
        """,
    ),
    (
        180,
        "ice_edger",
        """
        CREATE TABLE ice_edgers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            blade_used_minutes INTEGER NOT NULL DEFAULT 0,
            charge_bps INTEGER NOT NULL DEFAULT 10000,
            status TEXT NOT NULL DEFAULT 'ready',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_ice_edgers_status
            ON ice_edgers (status, code);
        CREATE TABLE edger_runs (
            id INTEGER PRIMARY KEY,
            edger_id INTEGER NOT NULL REFERENCES ice_edgers(id),
            corner TEXT NOT NULL,
            proud_before_mm INTEGER NOT NULL,
            passes INTEGER NOT NULL,
            shaved_mm INTEGER NOT NULL,
            minutes INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            operator_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_edger_runs_edger
            ON edger_runs (edger_id, started_at);
        CREATE TABLE corner_surveys (
            id INTEGER PRIMARY KEY,
            corner TEXT NOT NULL,
            proud_mm INTEGER NOT NULL,
            surveyed_at TEXT NOT NULL,
            surveyor_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_corner_surveys_corner
            ON corner_surveys (corner, surveyed_at);
        CREATE TABLE edger_blade_changes (
            id INTEGER PRIMARY KEY,
            edger_id INTEGER NOT NULL REFERENCES ice_edgers(id),
            changed_at TEXT NOT NULL,
            cost_cents INTEGER NOT NULL,
            fitter_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_edger_blade_changes_edger
            ON edger_blade_changes (edger_id, changed_at);
        """,
    ),
)
