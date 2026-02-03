"""Field club migrations (279-280), append-only.

Falconry and mycology club rows. Each entry is checksum-pinned
when applied; never edit a shipped entry, add the next version.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

FIELD_CLUB_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        279,
        "falconry",
        migration(
            table(
                "falconry_birds",
                "code TEXT NOT NULL UNIQUE",
                "species TEXT NOT NULL",
                "keeper_name TEXT NOT NULL",
                "target_weight_grams INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_falconry_birds_status", "status, species"),
            ),
            table(
                "falconry_weigh_ins",
                "bird_id INTEGER NOT NULL REFERENCES falconry_birds(id)",
                "weighed_at TEXT NOT NULL",
                "weight_grams INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_falconry_weigh_bird", "bird_id, weighed_at"),
            ),
            table(
                "falconry_flights",
                "bird_id INTEGER NOT NULL REFERENCES falconry_birds(id)",
                "flown_at TEXT NOT NULL",
                "minutes INTEGER NOT NULL",
                "quarry_kind TEXT NOT NULL",
                "outcome TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_falconry_flights_bird", "bird_id, flown_at"),
            ),
        ),
    ),
    (
        280,
        "mycology",
        migration(
            table(
                "mycology_forays",
                "code TEXT NOT NULL UNIQUE",
                "wood TEXT NOT NULL",
                "leader_name TEXT NOT NULL",
                "starts_at TEXT NOT NULL",
                "places INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'planned'",
                index=("idx_mycology_forays_status", "status, starts_at"),
            ),
            table(
                "mycology_bookings",
                "foray_id INTEGER NOT NULL REFERENCES mycology_forays(id)",
                "member_name TEXT NOT NULL",
                "member_kind TEXT NOT NULL",
                "booked_at TEXT NOT NULL",
                "fee_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'booked'",
                index=("idx_mycology_bookings_foray", "foray_id, status"),
            ),
            table(
                "mycology_finds",
                "foray_id INTEGER NOT NULL REFERENCES mycology_forays(id)",
                "species TEXT NOT NULL",
                "edibility TEXT NOT NULL",
                "weight_grams INTEGER NOT NULL",
                "found_at TEXT NOT NULL",
                "identifier_name TEXT NOT NULL DEFAULT ''",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_mycology_finds_foray", "foray_id, found_at"),
            ),
        ),
    ),
)
