"""Jersey, vending, account, and referral migrations (79-83), append-only.

Jerseys, vending, dehumidification, corporate accounts, and
referrals; the SQL text is byte-for-byte the shipped entries,
so checksum-pinned entries are untouched. Never edit a shipped entry, add the next
version.
"""

from __future__ import annotations

JERSEYS_VENDING_ACCOUNTS_REFERRALS_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        79,
        "jerseys",
        """
        CREATE TABLE kit_items (
            id INTEGER PRIMARY KEY,
            team_name TEXT NOT NULL, garment TEXT NOT NULL, size TEXT NOT NULL,
            number INTEGER NOT NULL, condition TEXT NOT NULL DEFAULT 'good',
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_kit_items_team ON kit_items (team_name, garment, number);
        CREATE TABLE kit_issues (
            id INTEGER PRIMARY KEY,
            item_id INTEGER NOT NULL REFERENCES kit_items(id),
            player_name TEXT NOT NULL, issued_at TEXT NOT NULL, due_at TEXT NOT NULL,
            returned_at TEXT, deposit_cents INTEGER NOT NULL DEFAULT 5000,
            return_condition TEXT NOT NULL DEFAULT '',
            charged_cents INTEGER NOT NULL DEFAULT 0,
            refund_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'issued',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE laundry_batches (
            id INTEGER PRIMARY KEY,
            sent_at TEXT NOT NULL, returned_at TEXT,
            pieces_sent INTEGER NOT NULL, pieces_returned INTEGER NOT NULL DEFAULT 0,
            cost_cents INTEGER NOT NULL DEFAULT 0, vendor TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'sent',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        80,
        "vending",
        """
        CREATE TABLE vending_machines (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE, location TEXT NOT NULL, kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE vending_slots (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES vending_machines(id),
            slot_code TEXT NOT NULL, product TEXT NOT NULL,
            capacity INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
            price_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_vending_slots_machine ON vending_slots (machine_id, slot_code);
        CREATE TABLE vending_sales (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES vending_machines(id),
            slot_id INTEGER NOT NULL REFERENCES vending_slots(id),
            sold_at TEXT NOT NULL, product TEXT NOT NULL,
            price_cents INTEGER NOT NULL DEFAULT 0, payment TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE vending_refills (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES vending_machines(id),
            refilled_at TEXT NOT NULL, refilled_by TEXT NOT NULL,
            units_added INTEGER NOT NULL DEFAULT 0,
            cash_collected_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        81,
        "dehumidification",
        """
        CREATE TABLE dehumidifiers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            sheet_id INTEGER NOT NULL REFERENCES ice_sheets(id),
            capacity_litres_per_day INTEGER NOT NULL, desiccant TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE humidity_readings (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES dehumidifiers(id),
            recorded_at TEXT NOT NULL, temp_tenths_c INTEGER NOT NULL,
            rh_pct INTEGER NOT NULL, dew_point_tenths_c INTEGER NOT NULL,
            band TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_humidity_readings_unit ON humidity_readings (unit_id, recorded_at);
        CREATE TABLE regeneration_cycles (
            id INTEGER PRIMARY KEY,
            unit_id INTEGER NOT NULL REFERENCES dehumidifiers(id),
            started_at TEXT NOT NULL, ended_at TEXT,
            water_removed_litres INTEGER NOT NULL DEFAULT 0,
            energy_kwh_tenths INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'running',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        82,
        "corporate_accounts",
        """
        CREATE TABLE corporate_accounts (
            id INTEGER PRIMARY KEY,
            company_name TEXT NOT NULL UNIQUE, contact_email TEXT NOT NULL,
            credit_limit_cents INTEGER NOT NULL DEFAULT 0,
            terms_days INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE corporate_invoices (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES corporate_accounts(id),
            issued_at TEXT NOT NULL, due_at TEXT NOT NULL,
            amount_cents INTEGER NOT NULL DEFAULT 0,
            paid_cents INTEGER NOT NULL DEFAULT 0, description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_corporate_invoices_due ON corporate_invoices (due_at);
        CREATE TABLE corporate_payments (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES corporate_invoices(id),
            paid_at TEXT NOT NULL, amount_cents INTEGER NOT NULL DEFAULT 0,
            method TEXT NOT NULL, reference TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        83,
        "referrals",
        """
        CREATE TABLE referral_codes (
            id INTEGER PRIMARY KEY,
            owner_name TEXT NOT NULL, owner_email TEXT NOT NULL,
            code TEXT NOT NULL UNIQUE,
            reward_cents INTEGER NOT NULL DEFAULT 1000,
            issued_at TEXT NOT NULL,
            max_referrals INTEGER NOT NULL DEFAULT 50,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE referrals (
            id INTEGER PRIMARY KEY,
            code_id INTEGER NOT NULL REFERENCES referral_codes(id),
            referred_name TEXT NOT NULL, referred_email TEXT NOT NULL,
            signed_up_at TEXT NOT NULL, qualified_at TEXT,
            first_spend_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_referrals_email ON referrals (referred_email);
        CREATE TABLE referral_rewards (
            id INTEGER PRIMARY KEY,
            referral_id INTEGER NOT NULL REFERENCES referrals(id),
            beneficiary_email TEXT NOT NULL, issued_at TEXT NOT NULL,
            expires_at TEXT NOT NULL, amount_cents INTEGER NOT NULL DEFAULT 0,
            redeemed_at TEXT, status TEXT NOT NULL DEFAULT 'issued',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """,
    ),
)
