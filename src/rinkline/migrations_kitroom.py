"""Kit-room migrations (177-180), append-only.

Goalie kit, team sticks, rental helmets, and the ice edger.
Each entry is checksum-pinned when applied; never edit a shipped
entry, add the next version. Column order matches each slice's
spec order exactly, and indexes follow the services' lookups
(loans per kit, issues per stock, hires per helmet, runs per
edger)."""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

KITROOM_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        177,
        "goalie_kit",
        migration(
            table(
                "goalie_kit_items",
                "code TEXT NOT NULL UNIQUE",
                "piece TEXT NOT NULL",
                "size_label TEXT NOT NULL",
                "pad_length_mm INTEGER NOT NULL DEFAULT 0",
                "manufactured_at TEXT",
                "deposit_cents INTEGER NOT NULL",
                "available_from TEXT",
                "status TEXT NOT NULL DEFAULT 'available'",
                index=("idx_goalie_kit_items_status", "status, piece"),
            ),
            table(
                "goalie_kit_loans",
                "kit_id INTEGER NOT NULL REFERENCES goalie_kit_items(id)",
                "borrower_name TEXT NOT NULL",
                "ankle_knee_mm INTEGER NOT NULL",
                "loaned_at TEXT NOT NULL",
                "due_at TEXT NOT NULL",
                "returned_at TEXT",
                "deposit_held_cents INTEGER NOT NULL DEFAULT 0",
                "damage_cents INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'out'",
                index=("idx_goalie_kit_loans_kit", "kit_id, status"),
            ),
            table(
                "goalie_kit_damage",
                "loan_id INTEGER NOT NULL REFERENCES goalie_kit_loans(id)",
                "kind TEXT NOT NULL",
                "charge_cents INTEGER NOT NULL",
                "found_at TEXT NOT NULL",
                "waived INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_goalie_kit_damage_loan", "loan_id, status"),
            ),
        ),
    ),
    (
        178,
        "stick_room",
        migration(
            table(
                "stick_stock",
                "code TEXT NOT NULL UNIQUE",
                "hand TEXT NOT NULL",
                "curve TEXT NOT NULL",
                "lie INTEGER NOT NULL",
                "rated_flex INTEGER NOT NULL",
                "length_mm INTEGER NOT NULL",
                "bought INTEGER NOT NULL",
                "on_hand INTEGER NOT NULL",
                "unit_price_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'in_stock'",
                index=("idx_stick_stock_curve", "status, curve"),
            ),
            table(
                "stick_issues",
                "stock_id INTEGER NOT NULL REFERENCES stick_stock(id)",
                "player_name TEXT NOT NULL",
                "weight_grams INTEGER NOT NULL",
                "cut_mm INTEGER NOT NULL DEFAULT 0",
                "effective_flex INTEGER NOT NULL",
                "issued_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'in_play'",
                index=("idx_stick_issues_stock", "stock_id, status"),
            ),
            table(
                "stick_breakages",
                "issue_id INTEGER NOT NULL REFERENCES stick_issues(id)",
                "spot TEXT NOT NULL",
                "broken_at TEXT NOT NULL",
                "warranty INTEGER NOT NULL DEFAULT 0",
                "credit_cents INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_stick_breakages_issue", "issue_id, status"),
            ),
        ),
    ),
    (
        179,
        "helmet_hire",
        migration(
            table(
                "hire_helmets",
                "code TEXT NOT NULL UNIQUE",
                "shell_size TEXT NOT NULL",
                "manufactured_at TEXT NOT NULL",
                "liner_washes INTEGER NOT NULL DEFAULT 0",
                "hires INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'available'",
                index=("idx_hire_helmets_size", "status, shell_size"),
            ),
            table(
                "helmet_hires",
                "helmet_id INTEGER NOT NULL REFERENCES hire_helmets(id)",
                "hirer_name TEXT NOT NULL",
                "head_mm INTEGER NOT NULL",
                "hired_at TEXT NOT NULL",
                "returned_at TEXT",
                "fee_cents INTEGER NOT NULL DEFAULT 500",
                "impact INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'out'",
                index=("idx_helmet_hires_helmet", "helmet_id, status"),
            ),
            table(
                "helmet_liner_washes",
                "helmet_id INTEGER NOT NULL REFERENCES hire_helmets(id)",
                "washed_at TEXT NOT NULL",
                "liner_replaced INTEGER NOT NULL DEFAULT 0",
                "washer_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_helmet_liner_washes_helmet", "helmet_id, washed_at"),
            ),
        ),
    ),
    (
        180,
        "ice_edger",
        migration(
            table(
                "ice_edgers",
                "code TEXT NOT NULL UNIQUE",
                "blade_used_minutes INTEGER NOT NULL DEFAULT 0",
                "charge_bps INTEGER NOT NULL DEFAULT 10000",
                "status TEXT NOT NULL DEFAULT 'ready'",
                index=("idx_ice_edgers_status", "status, code"),
            ),
            table(
                "edger_runs",
                "edger_id INTEGER NOT NULL REFERENCES ice_edgers(id)",
                "corner TEXT NOT NULL",
                "proud_before_mm INTEGER NOT NULL",
                "passes INTEGER NOT NULL",
                "shaved_mm INTEGER NOT NULL",
                "minutes INTEGER NOT NULL",
                "started_at TEXT NOT NULL",
                "operator_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_edger_runs_edger", "edger_id, started_at"),
            ),
            table(
                "corner_surveys",
                "corner TEXT NOT NULL",
                "proud_mm INTEGER NOT NULL",
                "surveyed_at TEXT NOT NULL",
                "surveyor_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_corner_surveys_corner", "corner, surveyed_at"),
            ),
            table(
                "edger_blade_changes",
                "edger_id INTEGER NOT NULL REFERENCES ice_edgers(id)",
                "changed_at TEXT NOT NULL",
                "cost_cents INTEGER NOT NULL",
                "fitter_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_edger_blade_changes_edger", "edger_id, changed_at"),
            ),
        ),
    ),
)
