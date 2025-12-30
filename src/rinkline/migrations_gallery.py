"""Gallery migrations (274-276), append-only.

Ice sculpture, canoe club, and mineral club rows. Each entry
is checksum-pinned when applied; never edit a shipped entry,
add the next version.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

GALLERY_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        274,
        "ice_sculpture",
        migration(
            table(
                "sculpture_blocks",
                "code TEXT NOT NULL UNIQUE",
                "kind TEXT NOT NULL",
                "weight_kg INTEGER NOT NULL",
                "price_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'stored'",
                index=("idx_sculpture_blocks_status", "status, kind"),
            ),
            table(
                "ice_sculptures",
                "block_id INTEGER NOT NULL REFERENCES sculpture_blocks(id)",
                "title TEXT NOT NULL",
                "carver_name TEXT NOT NULL",
                "detail TEXT NOT NULL",
                "started_at TEXT NOT NULL",
                "displayed_at TEXT",
                "commission_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'carving'",
                index=("idx_ice_sculptures_block", "block_id, status"),
            ),
            table(
                "sculpture_melt_checks",
                "sculpture_id INTEGER NOT NULL REFERENCES ice_sculptures(id)",
                "checked_at TEXT NOT NULL",
                "remaining_kg INTEGER NOT NULL",
                "loss_bp INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_melt_checks_sculpture", "sculpture_id, checked_at"),
            ),
        ),
    ),
    (
        275,
        "canoe_club",
        migration(
            table(
                "canoes",
                "code TEXT NOT NULL UNIQUE",
                "kind TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'racked'",
                index=("idx_canoes_status", "status, kind"),
            ),
            table(
                "canoe_members",
                "name TEXT NOT NULL",
                "tier TEXT NOT NULL",
                "email TEXT NOT NULL UNIQUE",
                "joined_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_canoe_members_tier", "tier, status"),
            ),
            table(
                "canoe_bookings",
                "canoe_id INTEGER NOT NULL REFERENCES canoes(id)",
                "member_id INTEGER NOT NULL REFERENCES canoe_members(id)",
                "starts_at TEXT NOT NULL",
                "ends_at TEXT NOT NULL",
                "paddlers INTEGER NOT NULL",
                "gear_kg INTEGER NOT NULL",
                "fee_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'booked'",
                index=("idx_canoe_bookings_canoe", "canoe_id, starts_at"),
            ),
            table(
                "canoe_buoyancy_checks",
                "canoe_id INTEGER NOT NULL REFERENCES canoes(id)",
                "checked_at TEXT NOT NULL",
                "checker_name TEXT NOT NULL",
                "reserve_bp INTEGER NOT NULL",
                "passed INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_buoyancy_checks_canoe", "canoe_id, checked_at"),
            ),
        ),
    ),
    (
        276,
        "mineral_club",
        migration(
            table(
                "mineral_specimens",
                "code TEXT NOT NULL UNIQUE",
                "species TEXT NOT NULL",
                "weight_grams INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'cabinet'",
                index=("idx_mineral_specimens_status", "status, species"),
            ),
            table(
                "mineral_loans",
                "specimen_id INTEGER NOT NULL REFERENCES mineral_specimens(id)",
                "borrower_name TEXT NOT NULL",
                "loaned_at TEXT NOT NULL",
                "due_at TEXT NOT NULL",
                "returned_at TEXT",
                "deposit_cents INTEGER NOT NULL",
                "late_fee_cents INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'out'",
                index=("idx_mineral_loans_specimen", "specimen_id, status"),
            ),
            table(
                "mineral_tests",
                "specimen_id INTEGER NOT NULL REFERENCES mineral_specimens(id)",
                "tested_at TEXT NOT NULL",
                "tester_name TEXT NOT NULL",
                "scratch_x10 INTEGER NOT NULL",
                "gravity_x100 INTEGER NOT NULL",
                "passed INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_mineral_tests_specimen", "specimen_id, tested_at"),
            ),
        ),
    ),
)
