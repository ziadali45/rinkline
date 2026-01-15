"""Studio and field migrations (277-278), append-only.

Calligraphy studio and metal detecting club rows. Each entry
is checksum-pinned when applied; never edit a shipped entry,
add the next version.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

STUDIO_FIELD_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        277,
        "calligraphy_studio",
        migration(
            table(
                "calligraphy_nibs",
                "code TEXT NOT NULL UNIQUE",
                "kind TEXT NOT NULL",
                "width_tenths_mm INTEGER NOT NULL",
                "strokes_used INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'in_use'",
                index=("idx_calligraphy_nibs_status", "status, kind"),
            ),
            table(
                "calligraphy_ink_batches",
                "code TEXT NOT NULL UNIQUE",
                "colour TEXT NOT NULL",
                "pigment_grams INTEGER NOT NULL",
                "water_ml INTEGER NOT NULL",
                "strength_bp INTEGER NOT NULL",
                "mixed_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'usable'",
                index=("idx_calligraphy_ink_status", "status, colour"),
            ),
            table(
                "calligraphy_commissions",
                "client_name TEXT NOT NULL",
                "script TEXT NOT NULL",
                "letters INTEGER NOT NULL",
                "sheets INTEGER NOT NULL",
                "fee_cents INTEGER NOT NULL",
                "due_at TEXT NOT NULL",
                "delivered_at TEXT",
                "status TEXT NOT NULL DEFAULT 'quoted'",
                index=("idx_calligraphy_commissions_due", "status, due_at"),
            ),
        ),
    ),
    (
        278,
        "metal_detecting",
        migration(
            table(
                "detecting_fields",
                "code TEXT NOT NULL UNIQUE",
                "parish TEXT NOT NULL",
                "area_m2 INTEGER NOT NULL",
                "landowner_name TEXT NOT NULL",
                "consent_expires_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'consented'",
                index=("idx_detecting_fields_status", "status, parish"),
            ),
            table(
                "detecting_sweeps",
                "field_id INTEGER NOT NULL REFERENCES detecting_fields(id)",
                "detector_name TEXT NOT NULL",
                "swept_at TEXT NOT NULL",
                "minutes INTEGER NOT NULL",
                "coil_cm INTEGER NOT NULL",
                "coverage_m2 INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_detecting_sweeps_field", "field_id, swept_at"),
            ),
            table(
                "detecting_finds",
                "field_id INTEGER NOT NULL REFERENCES detecting_fields(id)",
                "finder_name TEXT NOT NULL",
                "kind TEXT NOT NULL",
                "found_at TEXT NOT NULL",
                "value_cents INTEGER NOT NULL",
                "landowner_share_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_detecting_finds_field", "field_id, found_at"),
            ),
        ),
    ),
)
