"""Resale, snow clearance, and seeding migrations (219-221), append-only.

Ticket resale, snow clearance, and tournament seeding; the
SQL text is byte-for-byte the shipped entries, so
checksum-pinned entries are untouched. Never edit a shipped entry, add the next
version.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

RESALE_SNOW_SEEDING_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        219,
        "ticket_resale",
        migration(
            table(
                "resale_listings",
                "ticket_ref TEXT NOT NULL",
                "event_name TEXT NOT NULL",
                "event_starts_at TEXT NOT NULL",
                "seat_label TEXT NOT NULL",
                "face_value_cents INTEGER NOT NULL",
                "price_cents INTEGER NOT NULL",
                "seller_name TEXT NOT NULL",
                "seller_email TEXT NOT NULL",
                "resale_count INTEGER NOT NULL DEFAULT 0",
                "listed_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'listed'",
                index=("idx_resale_listings_ref", "ticket_ref, status"),
            ),
            table(
                "resale_sales",
                "listing_id INTEGER NOT NULL REFERENCES resale_listings(id)",
                "buyer_name TEXT NOT NULL",
                "buyer_email TEXT NOT NULL",
                "price_cents INTEGER NOT NULL",
                "fee_cents INTEGER NOT NULL DEFAULT 0",
                "bought_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'paid'",
                index=("idx_resale_sales_listing", "listing_id, status"),
            ),
            table(
                "resale_payouts",
                "sale_id INTEGER NOT NULL REFERENCES resale_sales(id)",
                "amount_cents INTEGER NOT NULL",
                "paid_at TEXT NOT NULL",
                "operator_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_resale_payouts_sale", "sale_id, paid_at"),
            ),
            table(
                "resale_disputes",
                "sale_id INTEGER NOT NULL REFERENCES resale_sales(id)",
                "lodged_at TEXT NOT NULL",
                "reason TEXT NOT NULL",
                "outcome TEXT NOT NULL DEFAULT ''",
                "status TEXT NOT NULL DEFAULT 'open'",
                index=("idx_resale_disputes_sale", "sale_id, status"),
            ),
        ),
    ),
    (
        220,
        "snow_clearance",
        migration(
            table(
                "snow_contracts",
                "contractor_name TEXT NOT NULL",
                "contractor_email TEXT NOT NULL",
                "zones TEXT NOT NULL",
                "season_starts_at TEXT NOT NULL",
                "season_ends_at TEXT NOT NULL",
                "trigger_mm INTEGER NOT NULL",
                "visit_rate_cents INTEGER NOT NULL",
                "response_minutes INTEGER NOT NULL",
                "salt_allowance_kg INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_snow_contracts_status", "status, season_starts_at"),
            ),
            table(
                "snow_visits",
                "contract_id INTEGER NOT NULL REFERENCES snow_contracts(id)",
                "called_at TEXT NOT NULL",
                "arrived_at TEXT NOT NULL",
                "finished_at TEXT NOT NULL",
                "depth_mm INTEGER NOT NULL",
                "zones_cleared TEXT NOT NULL",
                "salt_kg INTEGER NOT NULL DEFAULT 0",
                "kind TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'complete'",
                index=("idx_snow_visits_contract", "contract_id, called_at"),
            ),
            table(
                "snow_salt_topups",
                "contract_id INTEGER NOT NULL REFERENCES snow_contracts(id)",
                "extra_kg INTEGER NOT NULL",
                "approved_at TEXT NOT NULL",
                "operator_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_snow_topups_contract", "contract_id, approved_at"),
            ),
            table(
                "snow_payments",
                "contract_id INTEGER NOT NULL REFERENCES snow_contracts(id)",
                "amount_cents INTEGER NOT NULL",
                "paid_at TEXT NOT NULL",
                "operator_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_snow_payments_contract", "contract_id, paid_at"),
            ),
        ),
    ),
    (
        221,
        "tournament_seeding",
        migration(
            table(
                "seeding_pools",
                "tournament_name TEXT NOT NULL",
                "division TEXT NOT NULL",
                "bracket_size INTEGER NOT NULL",
                "entries_close_at TEXT NOT NULL",
                "first_match_at TEXT",
                "status TEXT NOT NULL DEFAULT 'open'",
                index=("idx_seeding_pools_status", "status, entries_close_at"),
            ),
            table(
                "seeding_entrants",
                "pool_id INTEGER NOT NULL REFERENCES seeding_pools(id)",
                "entrant_name TEXT NOT NULL",
                "points INTEGER NOT NULL DEFAULT 0",
                "seed INTEGER NOT NULL DEFAULT 0",
                "entered_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'entered'",
                index=("idx_seeding_entrants_pool", "pool_id, seed"),
            ),
            table(
                "seeding_meetings",
                "pool_id INTEGER NOT NULL REFERENCES seeding_pools(id)",
                "winner_id INTEGER NOT NULL REFERENCES seeding_entrants(id)",
                "loser_id INTEGER NOT NULL REFERENCES seeding_entrants(id)",
                "met_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_seeding_meetings_pool", "pool_id, met_at"),
            ),
            table(
                "seeding_disputes",
                "entrant_id INTEGER NOT NULL REFERENCES seeding_entrants(id)",
                "lodged_at TEXT NOT NULL",
                "reason TEXT NOT NULL",
                "corrected_points INTEGER",
                "status TEXT NOT NULL DEFAULT 'open'",
                index=("idx_seeding_disputes_entrant", "entrant_id, status"),
            ),
        ),
    ),
)
