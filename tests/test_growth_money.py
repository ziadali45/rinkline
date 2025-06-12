"""Growth slices: ice auctions, dynamic pricing, asset register."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from rinkline import asset_register, dynamic_pricing, ice_auction
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Store


def _lot(store: Store) -> int:
    lot = ice_auction.create_lot(
        store,
        "Main sheet",
        "2027-02-01T20:00:00Z",
        "2027-02-01T21:00:00Z",
        "2027-01-25T09:00:00Z",
        "2027-01-30T12:00:00Z",
        10_000,
        500,
    )
    return int(lot["id"])


def test_auction_reserve_increment_and_self_outbid(store: Store) -> None:
    assert ice_auction.minimum_next_bid(0, 10_000, 500) == 10_000
    assert ice_auction.minimum_next_bid(10_000, 10_000, 500) == 10_500
    assert ice_auction.deposit_due_cents(10_501) == 2_626
    lot_id = _lot(store)
    with pytest.raises(ValidationError, match="at least 10000"):
        ice_auction.place_bid(
            store, lot_id, "Ana", "ana@example.com", 9_999, "2027-01-26T10:00:00Z"
        )
    ice_auction.place_bid(store, lot_id, "Ana", "ana@example.com", 10_000, "2027-01-26T10:00:00Z")
    with pytest.raises(ConflictError, match="cannot outbid themselves"):
        ice_auction.place_bid(
            store, lot_id, "Ana", "ana@example.com", 10_500, "2027-01-26T11:00:00Z"
        )
    with pytest.raises(ValidationError, match="at least 10500"):
        ice_auction.place_bid(store, lot_id, "Bo", "bo@example.com", 10_499, "2027-01-26T11:00:00Z")
    ice_auction.place_bid(store, lot_id, "Bo", "bo@example.com", 10_500, "2027-01-26T11:00:00Z")
    position = ice_auction.lot_position(store, lot_id)
    assert position["highest_bid_cents"] == 10_500
    assert position["minimum_next_bid_cents"] == 11_000
    with pytest.raises(ConflictError, match="already has bids"):
        ice_auction.cancel_lot(store, lot_id)


def test_auction_anti_snipe_close_and_settle(store: Store) -> None:
    lot_id = _lot(store)
    ice_auction.place_bid(store, lot_id, "Ana", "ana@example.com", 10_000, "2027-01-30T11:57:00Z")
    lot = store.get("auction_lots", lot_id)
    assert lot["closes_at"] == "2027-01-30T12:05:00Z"
    assert lot["extensions"] == 1
    with pytest.raises(ConflictError, match="cannot close before"):
        ice_auction.close_lot(store, lot_id, "2027-01-30T12:04:00Z")
    closed = ice_auction.close_lot(store, lot_id, "2027-01-30T12:05:00Z")
    assert closed["status"] == "closed"
    assert closed["winner_name"] == "Ana"
    assert ice_auction.lot_position(store, lot_id)["deposit_due_cents"] == 2_500
    with pytest.raises(ValidationError, match="exceeds the hammer"):
        ice_auction.settle_lot(store, lot_id, 10_001, "2027-01-31T09:00:00Z", "card", "manager-one")
    ice_auction.settle_lot(store, lot_id, 2_500, "2027-01-31T09:00:00Z", "card", "manager-one")
    assert store.get("auction_lots", lot_id)["status"] == "closed"
    ice_auction.settle_lot(store, lot_id, 7_500, "2027-02-01T09:00:00Z", "transfer", "manager-one")
    assert store.get("auction_lots", lot_id)["status"] == "settled"
    summary = ice_auction.auction_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert summary["hammer_cents"] == 10_000
    assert summary["sell_through_basis_points"] == 10_000


def test_auction_unsold_and_cancel_paths(store: Store) -> None:
    lot_id = _lot(store)
    closed = ice_auction.close_lot(store, lot_id, "2027-01-30T12:00:00Z")
    assert closed["status"] == "unsold"
    other = _lot(store)
    assert ice_auction.cancel_lot(store, other)["status"] == "cancelled"
    with pytest.raises(ValidationError, match="close before the slot"):
        ice_auction.create_lot(
            store,
            "Main sheet",
            "2027-02-01T20:00:00Z",
            "2027-02-01T21:00:00Z",
            "2027-01-25T09:00:00Z",
            "2027-02-01T20:30:00Z",
            10_000,
            500,
        )


def _rule(store: Store) -> int:
    rule = dynamic_pricing.add_rule(
        store, "public-standard", "public", 1_000, 2_000, 12_500, 8_000, 1_500, 1_000, 7, 500
    )
    return int(rule["id"])


def test_pricing_quote_order_clamps_and_thresholds(store: Store) -> None:
    price, applied = dynamic_pricing.quote_price(
        1_000,
        12_500,
        8_000,
        1_500,
        1_000,
        7,
        500,
        2_000,
        peak=True,
        occupancy_bps=9_000,
        days_ahead=8,
    )
    assert (price, applied) == (1_294, ("peak", "occupancy", "early_bird"))
    flat, flat_applied = dynamic_pricing.quote_price(
        1_000,
        12_500,
        8_000,
        1_500,
        1_000,
        7,
        500,
        2_000,
        peak=False,
        occupancy_bps=7_999,
        days_ahead=6,
    )
    assert (flat, flat_applied) == (1_000, ())
    capped, capped_applied = dynamic_pricing.quote_price(
        1_900,
        12_500,
        8_000,
        1_500,
        0,
        7,
        500,
        2_000,
        peak=True,
        occupancy_bps=9_000,
        days_ahead=0,
    )
    assert (capped, capped_applied) == (2_000, ("peak", "occupancy", "cap"))
    rule_id = _rule(store)
    # 2027-01-16 is a Saturday: weekend peak, quoted 8 days ahead.
    quote = dynamic_pricing.quote_session(
        store, rule_id, "2027-01-16T10:00:00Z", "2027-01-08T10:00:00Z", 9_000, "operator-one"
    )
    assert quote["price_cents"] == 1_294
    assert quote["adjustments"] == "peak,occupancy,early_bird"
    with pytest.raises(ValidationError, match="precede the session"):
        dynamic_pricing.quote_session(
            store, rule_id, "2027-01-16T10:00:00Z", "2027-01-16T10:00:00Z", 0, "operator-one"
        )


def test_pricing_lock_expiry_and_redeem(store: Store) -> None:
    rule_id = _rule(store)
    lock = dynamic_pricing.lock_price(
        store,
        rule_id,
        "Ana",
        "ana@example.com",
        "2027-01-20T18:00:00Z",
        "2027-01-15T09:00:00Z",
        0,
    )
    # 72 hours from locking, before the session start.
    assert lock["expires_at"] == "2027-01-18T09:00:00Z"
    with pytest.raises(ConflictError, match="expired at"):
        dynamic_pricing.redeem_lock(store, int(lock["id"]), "2027-01-18T09:00:01Z")
    redeemed = dynamic_pricing.redeem_lock(store, int(lock["id"]), "2027-01-18T09:00:00Z")
    assert redeemed["status"] == "redeemed"
    second = dynamic_pricing.lock_price(
        store,
        rule_id,
        "Bo",
        "bo@example.com",
        "2027-01-17T18:00:00Z",
        "2027-01-15T09:00:00Z",
        0,
    )
    # Session start caps the 72-hour window.
    assert second["expires_at"] == "2027-01-17T18:00:00Z"
    swept = dynamic_pricing.expire_locks(store, "2027-01-17T18:00:01Z")
    assert swept["expired"] == 1
    assert store.get("price_locks", int(second["id"]))["status"] == "expired"


def test_asset_depreciation_curves_exact() -> None:
    assert asset_register.book_value_cents(120_000, 20_000, 20, "straight_line", 6) == 90_000
    assert asset_register.book_value_cents(120_000, 20_000, 20, "straight_line", 30) == 20_000
    assert asset_register.book_value_cents(100_000, 10_000, 20, "declining", 1) == 90_000
    assert asset_register.book_value_cents(100_000, 10_000, 20, "declining", 2) == 81_000
    assert asset_register.book_value_cents(100_000, 10_000, 20, "declining", 60) == 10_000
    bought = datetime(2027, 1, 15, tzinfo=UTC)
    assert asset_register.months_elapsed(bought, datetime(2027, 7, 14, tzinfo=UTC)) == 5
    assert asset_register.months_elapsed(bought, datetime(2027, 7, 15, tzinfo=UTC)) == 6


def test_asset_impair_dispose_and_write_off_gates(store: Store) -> None:
    asset = asset_register.register_asset(
        store,
        "RES-1",
        "Resurfacer",
        "plant",
        "2027-01-15T09:00:00Z",
        120_000,
        20_000,
        20,
        "straight_line",
    )
    aid = int(asset["id"])
    valued = asset_register.value_asset(store, aid, "2027-07-15T09:00:00Z", "manager-one")
    assert valued["book_cents"] == 90_000
    with pytest.raises(ValidationError, match="exceeds book value"):
        asset_register.impair_asset(
            store, aid, "2027-07-15T09:00:00Z", 90_001, "fire", "manager-one"
        )
    asset_register.impair_asset(store, aid, "2027-07-15T09:00:00Z", 10_000, "fire", "manager-one")
    assert asset_register.asset_position(store, aid, "2027-07-15T09:00:00Z")["book_cents"] == 80_000
    with pytest.raises(ConflictError, match="still carries"):
        asset_register.write_off_asset(store, aid, "2027-07-15T09:00:00Z")
    disposed = asset_register.dispose_asset(store, aid, "2027-07-15T10:00:00Z", 85_000)
    assert disposed["gain_loss_cents"] == 5_000
    assert disposed["status"] == "disposed"
    old = asset_register.register_asset(
        store,
        "SKT-9",
        "Skate batch",
        "skates",
        "2025-01-15T09:00:00Z",
        30_000,
        0,
        12,
        "straight_line",
    )
    written = asset_register.write_off_asset(store, int(old["id"]), "2027-01-15T09:00:00Z")
    assert written["status"] == "written_off"


def test_auction_relist_unsold_lot(store: Store) -> None:
    lot_id = _lot(store)
    ice_auction.close_lot(store, lot_id, "2027-01-30T12:00:00Z")
    relisted = ice_auction.relist_lot(store, lot_id, "2027-01-30T13:00:00Z", "2027-01-31T12:00:00Z")
    assert relisted["status"] == "open"
    assert relisted["reserve_cents"] == 10_000
    assert int(relisted["id"]) != lot_id
    with pytest.raises(ConflictError, match="open"):
        ice_auction.relist_lot(
            store, int(relisted["id"]), "2027-01-31T13:00:00Z", "2027-02-01T12:00:00Z"
        )
