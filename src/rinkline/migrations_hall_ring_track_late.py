"""Later rows split from ``migrations_hall_ring_track``, append-only.

The entries moved here keep their SQL byte for byte, so
checksums pinned in ``schema_migrations`` still match;
``migrations`` concatenates both halves in version order.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

HALL_RING_TRACK_LATE_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        301,
        "karate_club",
        migration(
            table(
                "kar_dojos",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "tatami_count INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'in_service'",
                index=("idx_kar_dojos_tatami_count", "tatami_count, status"),
            ),
            table(
                "kar_karateka",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "email TEXT NOT NULL UNIQUE",
                "grade TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_kar_karateka_grade", "grade, status"),
            ),
            table(
                "kar_bouts",
                "dojo_id INTEGER NOT NULL REFERENCES kar_dojos(id)",
                "aka_id INTEGER NOT NULL REFERENCES kar_karateka(id)",
                "ao_id INTEGER NOT NULL REFERENCES kar_karateka(id)",
                "starts_at TEXT NOT NULL",
                "member_kind TEXT NOT NULL",
                "fee_cents INTEGER NOT NULL",
                "refund_cents INTEGER NOT NULL DEFAULT 0",
                "aka_points INTEGER NOT NULL DEFAULT 0",
                "ao_points INTEGER NOT NULL DEFAULT 0",
                "senshu_id INTEGER NOT NULL DEFAULT 0",
                "winner_id INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'scheduled'",
                index=("idx_kar_bouts_dojo_id", "dojo_id, status"),
            ),
            table(
                "kar_scores",
                "bout_id INTEGER NOT NULL REFERENCES kar_bouts(id)",
                "karateka_id INTEGER NOT NULL REFERENCES kar_karateka(id)",
                "scored_at TEXT NOT NULL",
                "kind TEXT NOT NULL",
                "points INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_kar_scores_bout_id", "bout_id, status"),
            ),
            table(
                "kar_kata",
                "karateka_id INTEGER NOT NULL REFERENCES kar_karateka(id)",
                "performed_at TEXT NOT NULL",
                "technical_scores TEXT NOT NULL",
                "athletic_scores TEXT NOT NULL",
                "total_hundredths INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_kar_kata_karateka_id", "karateka_id, status"),
            ),
            table(
                "kar_gradings",
                "karateka_id INTEGER NOT NULL REFERENCES kar_karateka(id)",
                "graded_at TEXT NOT NULL",
                "from_grade TEXT NOT NULL",
                "to_grade TEXT NOT NULL",
                "passed INTEGER NOT NULL DEFAULT 0",
                "fee_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_kar_gradings_karateka_id", "karateka_id, status"),
            ),
        ),
    ),
    (
        302,
        "bowling_club",
        migration(
            table(
                "bowl_lanes",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "oil_pattern TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'in_service'",
                index=("idx_bowl_lanes_oil_pattern", "oil_pattern, status"),
            ),
            table(
                "bowl_bowlers",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "email TEXT NOT NULL UNIQUE",
                "average_pins INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_bowl_bowlers_status", "status"),
            ),
            table(
                "bowl_shoes",
                "code TEXT NOT NULL UNIQUE",
                "size_tenths INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'in_service'",
                index=("idx_bowl_shoes_size_tenths", "size_tenths, status"),
            ),
            table(
                "bowl_leagues",
                "code TEXT NOT NULL UNIQUE",
                "name TEXT NOT NULL",
                "starts_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_bowl_leagues_starts_at", "starts_at, status"),
            ),
            table(
                "bowl_games",
                "lane_id INTEGER NOT NULL REFERENCES bowl_lanes(id)",
                "bowler_id INTEGER NOT NULL REFERENCES bowl_bowlers(id)",
                "league_id INTEGER NOT NULL REFERENCES bowl_leagues(id)",
                "started_at TEXT NOT NULL",
                "member_kind TEXT NOT NULL",
                "fee_cents INTEGER NOT NULL",
                "refund_cents INTEGER NOT NULL DEFAULT 0",
                "handicap_pins INTEGER NOT NULL DEFAULT 0",
                "total_pins INTEGER NOT NULL DEFAULT 0",
                "total_with_handicap INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'scheduled'",
                index=("idx_bowl_games_lane_id", "lane_id, status"),
            ),
            table(
                "bowl_frames",
                "game_id INTEGER NOT NULL REFERENCES bowl_games(id)",
                "frame_number INTEGER NOT NULL",
                "rolled_at TEXT NOT NULL",
                "first_pins INTEGER NOT NULL",
                "second_pins INTEGER NOT NULL DEFAULT 0",
                "third_pins INTEGER NOT NULL DEFAULT 0",
                "cumulative_score INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_bowl_frames_game_id", "game_id, status"),
            ),
        ),
    ),
)
