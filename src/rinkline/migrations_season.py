"""Season-slice migrations (74+): passes, contracts, loyalty, cash.

Append-only like every migration module: once shipped, an entry's
SQL is checksum-pinned and must never be edited. New slices add
new entries at the end with the next version numbers.
"""

from __future__ import annotations

SEASON_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        74,
        "season_passes",
        """
        CREATE TABLE season_pass_products (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            price_cents INTEGER NOT NULL DEFAULT 0,
            max_entries INTEGER NOT NULL, guest_entries INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'on_sale',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE season_passes (
            id INTEGER PRIMARY KEY,
            product_id INTEGER NOT NULL REFERENCES season_pass_products(id),
            holder_name TEXT NOT NULL, holder_email TEXT NOT NULL,
            sold_at TEXT NOT NULL, valid_from TEXT NOT NULL, expires_at TEXT NOT NULL,
            max_entries INTEGER NOT NULL, entries_used INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0, frozen_at TEXT,
            frozen_days_total INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_season_passes_holder ON season_passes (holder_email, product_id);
        CREATE TABLE season_pass_scans (
            id INTEGER PRIMARY KEY,
            pass_id INTEGER NOT NULL REFERENCES season_passes(id),
            scanned_at TEXT NOT NULL, gate TEXT NOT NULL, session_kind TEXT NOT NULL,
            result TEXT NOT NULL, denial_reason TEXT NOT NULL DEFAULT '',
            entries_left_after INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_season_pass_scans_pass ON season_pass_scans (pass_id, scanned_at);
        """,
    ),
    (
        75,
        "ice_contracts",
        """
        CREATE TABLE ice_contracts (
            id INTEGER PRIMARY KEY,
            club_name TEXT NOT NULL, contact_email TEXT NOT NULL,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            rate_cents_per_hour INTEGER NOT NULL DEFAULT 0,
            deposit_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE contract_bookings (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES ice_contracts(id),
            starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
            minutes INTEGER NOT NULL, price_cents INTEGER NOT NULL DEFAULT 0,
            cancelled_at TEXT, refund_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_contract_bookings_window ON contract_bookings (starts_at, ends_at);
        CREATE TABLE contract_payments (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES ice_contracts(id),
            paid_at TEXT NOT NULL, amount_cents INTEGER NOT NULL DEFAULT 0,
            method TEXT NOT NULL, reference TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        76,
        "loyalty",
        """
        CREATE TABLE loyalty_accounts (
            id INTEGER PRIMARY KEY,
            member_name TEXT NOT NULL, member_email TEXT NOT NULL UNIQUE,
            joined_at TEXT NOT NULL,
            points_balance INTEGER NOT NULL DEFAULT 0,
            lifetime_points INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE loyalty_lots (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES loyalty_accounts(id),
            earned_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            points_earned INTEGER NOT NULL, points_remaining INTEGER NOT NULL,
            source TEXT NOT NULL, spent_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_loyalty_lots_expiry ON loyalty_lots (account_id, expires_at);
        CREATE TABLE loyalty_redemptions (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES loyalty_accounts(id),
            redeemed_at TEXT NOT NULL, points INTEGER NOT NULL,
            reward TEXT NOT NULL, value_cents INTEGER NOT NULL DEFAULT 0,
            balance_after INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        77,
        "cash_handling",
        """
        CREATE TABLE cash_tills (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE, location TEXT NOT NULL,
            float_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE cash_counts (
            id INTEGER PRIMARY KEY,
            till_id INTEGER NOT NULL REFERENCES cash_tills(id),
            counted_at TEXT NOT NULL, counted_by TEXT NOT NULL,
            expected_cents INTEGER NOT NULL DEFAULT 0,
            counted_cents INTEGER NOT NULL DEFAULT 0,
            variance_cents INTEGER NOT NULL DEFAULT 0,
            flag TEXT NOT NULL,
            notes_100 INTEGER NOT NULL DEFAULT 0, notes_50 INTEGER NOT NULL DEFAULT 0,
            notes_20 INTEGER NOT NULL DEFAULT 0, notes_10 INTEGER NOT NULL DEFAULT 0,
            notes_5 INTEGER NOT NULL DEFAULT 0, coins_100 INTEGER NOT NULL DEFAULT 0,
            coins_50 INTEGER NOT NULL DEFAULT 0, coins_20 INTEGER NOT NULL DEFAULT 0,
            coins_10 INTEGER NOT NULL DEFAULT 0, coins_5 INTEGER NOT NULL DEFAULT 0,
            coins_1 INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_cash_counts_till ON cash_counts (till_id, counted_at);
        CREATE TABLE bank_deposits (
            id INTEGER PRIMARY KEY,
            till_id INTEGER NOT NULL REFERENCES cash_tills(id),
            prepared_at TEXT NOT NULL, amount_cents INTEGER NOT NULL DEFAULT 0,
            bag_reference TEXT NOT NULL UNIQUE, banked_at TEXT,
            statement_cents INTEGER,
            status TEXT NOT NULL DEFAULT 'prepared',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        78,
        "permits",
        """
        CREATE TABLE permits (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, authority TEXT NOT NULL,
            reference TEXT NOT NULL UNIQUE, category TEXT NOT NULL,
            issued_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            validity_months INTEGER NOT NULL, fee_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_permits_expiry ON permits (expires_at);
        CREATE TABLE permit_renewals (
            id INTEGER PRIMARY KEY,
            permit_id INTEGER NOT NULL REFERENCES permits(id),
            renewed_at TEXT NOT NULL, new_expires_at TEXT NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 0, reference TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE permit_audits (
            id INTEGER PRIMARY KEY,
            permit_id INTEGER NOT NULL REFERENCES permits(id),
            audited_at TEXT NOT NULL, auditor TEXT NOT NULL,
            outcome TEXT NOT NULL, findings_count INTEGER NOT NULL DEFAULT 0,
            findings_due_at TEXT,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
