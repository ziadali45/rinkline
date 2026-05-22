"""Workshop depth migrations (269), append-only.

Glassblowing studio rows; the forge and workshop entries
split into ``migrations_workshop_next``. Each entry is checksum-pinned when applied;
never edit a shipped entry, add the next version.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

WORKSHOP_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        269,
        "glassblowing_studio",
        migration(
            table(
                "glass_furnaces",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "kind TEXT NOT NULL",
                "capacity_kg INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'cold'",
                index=("idx_glass_furnaces_status", "status, kind"),
            ),
            table(
                "glass_members",
                "name TEXT NOT NULL",
                "email TEXT NOT NULL UNIQUE",
                "joined_at TEXT NOT NULL",
                "skill TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_glass_members_skill", "skill, status"),
            ),
            table(
                "glass_batches",
                "code TEXT NOT NULL UNIQUE",
                "colour TEXT NOT NULL",
                "grams_total INTEGER NOT NULL",
                "grams_left INTEGER NOT NULL",
                "cullet_grams INTEGER NOT NULL",
                "price_cents_per_kg INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'available'",
                index=("idx_glass_batches_status", "status, colour"),
            ),
            table(
                "glass_pieces",
                "member_id INTEGER NOT NULL REFERENCES glass_members(id)",
                "title TEXT NOT NULL",
                "kind TEXT NOT NULL",
                "colour TEXT NOT NULL",
                "target_grams INTEGER NOT NULL",
                "thickness_mm INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'planned'",
                index=("idx_glass_pieces_member", "member_id, status"),
            ),
            table(
                "glass_bookings",
                "furnace_id INTEGER NOT NULL REFERENCES glass_furnaces(id)",
                "member_id INTEGER NOT NULL REFERENCES glass_members(id)",
                "fee_cents INTEGER NOT NULL",
                "starts_at TEXT NOT NULL",
                "ends_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'booked'",
                index=("idx_glass_bookings_furnace", "furnace_id, starts_at"),
            ),
            table(
                "glass_gathers",
                "piece_id INTEGER NOT NULL REFERENCES glass_pieces(id)",
                "batch_id INTEGER NOT NULL REFERENCES glass_batches(id)",
                "grams INTEGER NOT NULL",
                "gathered_at TEXT NOT NULL",
                "cost_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_glass_gathers_piece", "piece_id, status"),
            ),
            table(
                "glass_annealings",
                "piece_id INTEGER NOT NULL REFERENCES glass_pieces(id)",
                "started_at TEXT NOT NULL",
                "annealer_name TEXT NOT NULL",
                "soak_minutes INTEGER NOT NULL",
                "cooling_rate_c_per_hour INTEGER NOT NULL",
                "passed INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_glass_annealings_piece", "piece_id, started_at"),
            ),
            table(
                "glass_tools",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "kind TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'ready'",
                index=("idx_glass_tools_status", "status, kind"),
            ),
            table(
                "glass_inspections",
                "tool_id INTEGER NOT NULL REFERENCES glass_tools(id)",
                "checked_at TEXT NOT NULL",
                "checker_name TEXT NOT NULL",
                "wall_mm_x10 INTEGER NOT NULL",
                "passed INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_glass_inspections_tool", "tool_id, checked_at"),
            ),
            table(
                "glass_frit_lots",
                "code TEXT NOT NULL UNIQUE",
                "colour TEXT NOT NULL",
                "grams_total INTEGER NOT NULL",
                "grams_left INTEGER NOT NULL",
                "price_cents_per_kg INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'available'",
                index=("idx_glass_frit_status", "status, colour"),
            ),
            table(
                "glass_frit_uses",
                "piece_id INTEGER NOT NULL REFERENCES glass_pieces(id)",
                "frit_lot_id INTEGER NOT NULL REFERENCES glass_frit_lots(id)",
                "grams INTEGER NOT NULL",
                "used_at TEXT NOT NULL",
                "cost_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_glass_frit_uses_piece", "piece_id, status"),
            ),
        ),
    ),
)
