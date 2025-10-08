"""Growth migrations (209-211), append-only.

Ice-time auctions, dynamic pricing, guest wifi, rainwater
harvesting, team photo days, the fixed asset register, and equipment leasing.
Each entry is checksum-pinned when applied; never edit a
shipped entry, add the next version. Column order matches
each slice's spec order exactly.
"""

from __future__ import annotations

from rinkline.migrations_sql import migration, table

GROWTH_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        209,
        "ice_auction",
        migration(
            table(
                "auction_lots",
                "sheet_label TEXT NOT NULL",
                "slot_starts_at TEXT NOT NULL",
                "slot_ends_at TEXT NOT NULL",
                "opens_at TEXT NOT NULL",
                "closes_at TEXT NOT NULL",
                "reserve_cents INTEGER NOT NULL",
                "increment_cents INTEGER NOT NULL",
                "extensions INTEGER NOT NULL DEFAULT 0",
                "winning_bid_cents INTEGER NOT NULL DEFAULT 0",
                "winner_name TEXT NOT NULL DEFAULT ''",
                "status TEXT NOT NULL DEFAULT 'open'",
                index=("idx_auction_lots_status", "status, closes_at"),
            ),
            table(
                "auction_bids",
                "lot_id INTEGER NOT NULL REFERENCES auction_lots(id)",
                "bidder_name TEXT NOT NULL",
                "bidder_email TEXT NOT NULL",
                "amount_cents INTEGER NOT NULL",
                "placed_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_auction_bids_lot", "lot_id, amount_cents"),
            ),
            table(
                "auction_settlements",
                "lot_id INTEGER NOT NULL REFERENCES auction_lots(id)",
                "paid_cents INTEGER NOT NULL",
                "paid_at TEXT NOT NULL",
                "method TEXT NOT NULL",
                "operator_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_auction_settlements_lot", "lot_id, paid_at"),
            ),
        ),
    ),
    (
        210,
        "dynamic_pricing",
        migration(
            table(
                "pricing_rules",
                "name TEXT NOT NULL UNIQUE",
                "session_kind TEXT NOT NULL",
                "base_cents INTEGER NOT NULL",
                "peak_multiplier_bps INTEGER NOT NULL DEFAULT 12500",
                "occupancy_threshold_bps INTEGER NOT NULL DEFAULT 8000",
                "occupancy_uplift_bps INTEGER NOT NULL DEFAULT 1500",
                "early_bird_discount_bps INTEGER NOT NULL DEFAULT 1000",
                "early_bird_days INTEGER NOT NULL DEFAULT 7",
                "floor_cents INTEGER NOT NULL DEFAULT 0",
                "cap_cents INTEGER NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_pricing_rules_kind", "session_kind, status"),
            ),
            table(
                "price_quotes",
                "rule_id INTEGER NOT NULL REFERENCES pricing_rules(id)",
                "session_at TEXT NOT NULL",
                "quoted_at TEXT NOT NULL",
                "occupancy_bps INTEGER NOT NULL",
                "price_cents INTEGER NOT NULL",
                "adjustments TEXT NOT NULL DEFAULT ''",
                "operator_name TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_price_quotes_rule", "rule_id, quoted_at"),
            ),
            table(
                "price_locks",
                "rule_id INTEGER NOT NULL REFERENCES pricing_rules(id)",
                "customer_name TEXT NOT NULL",
                "customer_email TEXT NOT NULL",
                "session_at TEXT NOT NULL",
                "locked_price_cents INTEGER NOT NULL",
                "locked_at TEXT NOT NULL",
                "expires_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'active'",
                index=("idx_price_locks_status", "status, expires_at"),
            ),
        ),
    ),
    (
        211,
        "guest_wifi",
        migration(
            table(
                "wifi_vouchers",
                "code TEXT NOT NULL UNIQUE",
                "tier TEXT NOT NULL",
                "total_minutes INTEGER NOT NULL",
                "max_devices INTEGER NOT NULL",
                "used_minutes INTEGER NOT NULL DEFAULT 0",
                "issued_at TEXT NOT NULL",
                "expires_at TEXT NOT NULL",
                "status TEXT NOT NULL DEFAULT 'issued'",
                index=("idx_wifi_vouchers_status", "status, expires_at"),
            ),
            table(
                "wifi_sessions",
                "voucher_id INTEGER NOT NULL REFERENCES wifi_vouchers(id)",
                "device_label TEXT NOT NULL",
                "started_at TEXT NOT NULL",
                "ended_at TEXT NOT NULL DEFAULT ''",
                "minutes_used INTEGER NOT NULL DEFAULT 0",
                "status TEXT NOT NULL DEFAULT 'open'",
                index=("idx_wifi_sessions_voucher", "voucher_id, status"),
            ),
            table(
                "wifi_abuse_reports",
                "voucher_id INTEGER NOT NULL REFERENCES wifi_vouchers(id)",
                "kind TEXT NOT NULL",
                "reported_at TEXT NOT NULL",
                "reporter_name TEXT NOT NULL",
                "detail TEXT NOT NULL DEFAULT ''",
                "status TEXT NOT NULL DEFAULT 'recorded'",
                index=("idx_wifi_abuse_voucher", "voucher_id, reported_at"),
            ),
        ),
    ),
)
