"""Growth slices: guest wifi, rainwater harvesting, team photos."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from rinkline import guest_wifi, rainwater, team_photos
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Store


def test_wifi_tier_caps_and_exhaustion(store: Store) -> None:
    assert guest_wifi.remaining_minutes(60, 75) == 0
    voucher = guest_wifi.issue_voucher(
        store, "AB12-CD34", "basic", "2027-01-10T09:00:00Z", "2027-01-17T09:00:00Z"
    )
    vid = int(voucher["id"])
    assert (voucher["total_minutes"], voucher["max_devices"]) == (60, 1)
    session = guest_wifi.start_session(store, vid, "phone", "2027-01-10T10:00:00Z")
    with pytest.raises(ConflictError, match="already has 1 devices"):
        guest_wifi.start_session(store, vid, "laptop", "2027-01-10T10:05:00Z")
    ended = guest_wifi.end_session(store, int(session["id"]), "2027-01-10T11:01:00Z")
    # 61 started minutes against a 60-minute balance debits exactly 60.
    assert ended["minutes_used"] == 60
    assert store.get("wifi_vouchers", vid)["status"] == "exhausted"
    with pytest.raises(ConflictError, match="exhausted"):
        guest_wifi.start_session(store, vid, "phone", "2027-01-10T12:00:00Z")


def test_wifi_issue_rules_and_abuse_revoke(store: Store) -> None:
    with pytest.raises(ValidationError):
        guest_wifi.issue_voucher(
            store, "bad-code", "basic", "2027-01-10T09:00:00Z", "2027-01-17T09:00:00Z"
        )
    with pytest.raises(ValidationError, match="at most 30 days"):
        guest_wifi.issue_voucher(
            store, "AB12-CD34", "basic", "2027-01-10T09:00:00Z", "2027-03-01T09:00:00Z"
        )
    voucher = guest_wifi.issue_voucher(
        store, "EF56-GH78", "streaming", "2027-01-10T09:00:00Z", "2027-01-20T09:00:00Z"
    )
    vid = int(voucher["id"])
    guest_wifi.start_session(store, vid, "phone", "2027-01-10T10:00:00Z")
    guest_wifi.start_session(store, vid, "tablet", "2027-01-10T10:00:00Z")
    for day in ("11", "12"):
        guest_wifi.report_abuse(
            store, vid, "sharing", f"2027-01-{day}T09:00:00Z", "operator-one", ""
        )
    assert store.get("wifi_vouchers", vid)["status"] == "active"
    guest_wifi.report_abuse(store, vid, "sharing", "2027-01-13T09:00:00Z", "operator-one", "")
    assert store.get("wifi_vouchers", vid)["status"] == "revoked"
    position = guest_wifi.voucher_position(store, vid)
    assert position["remaining_minutes"] == 240


def test_rainwater_harvest_overflow_and_draw_gates(store: Store) -> None:
    assert rainwater.harvested_litres(5, 1_000, 8_500) == 0
    assert rainwater.harvested_litres(105, 1_000, 8_500) == 8_500
    assert rainwater.level_basis_points(2_500, 5_000) == 5_000
    tank = rainwater.register_tank(store, "TANK-1", 5_000, 1_000, 8_500)
    tid = int(tank["id"])
    reading = rainwater.record_rainfall(store, tid, "2027-01-10T09:00:00Z", 105, "operator-one")
    assert reading["harvested_litres"] == 5_000
    assert reading["overflow_litres"] == 3_500
    with pytest.raises(ConflictError, match="cannot draw"):
        rainwater.draw_water(store, tid, "2027-01-11T09:00:00Z", 5_001, "toilets", "operator-one")
    with pytest.raises(ConflictError, match="no filter change"):
        rainwater.draw_water(store, tid, "2027-01-11T09:00:00Z", 500, "flood_water", "operator-one")
    rainwater.change_filter(store, tid, "2027-01-11T08:00:00Z", 12_000, "manager-one")
    draw = rainwater.draw_water(
        store, tid, "2027-01-11T09:00:00Z", 500, "flood_water", "operator-one"
    )
    assert draw["litres"] == 500
    assert rainwater.tank_position(store, tid)["level_litres"] == 4_500
    with pytest.raises(ConflictError, match="within 90 days"):
        rainwater.draw_water(store, tid, "2027-04-15T09:00:00Z", 100, "flood_water", "operator-one")
    summary = rainwater.rainwater_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 5, 1, tzinfo=UTC)
    )
    assert summary["overflow_litres"] == 3_500
    assert summary["filter_cost_cents"] == 12_000


def _photo_day(store: Store) -> tuple[int, int]:
    day = team_photos.schedule_day(store, "Rinkline U14", "Pat Lens", "2027-02-06T09:00:00Z", 10)
    slot = team_photos.book_slot(store, int(day["id"]), "U14 A", "2027-02-06T09:00:00Z", 3)
    return int(day["id"]), int(slot["id"])


def test_photo_slot_window_overlap_and_consent_gate(store: Store) -> None:
    day_id, slot_id = _photo_day(store)
    with pytest.raises(ConflictError, match="overlaps"):
        team_photos.book_slot(store, day_id, "U14 B", "2027-02-06T09:05:00Z", 10)
    with pytest.raises(ValidationError, match="inside the photo day"):
        team_photos.book_slot(store, day_id, "U14 B", "2027-02-06T13:00:00Z", 10)
    team_photos.record_consent(store, slot_id, "Kid One", "Guardian One", 1, "2027-02-01T09:00:00Z")
    with pytest.raises(ConflictError, match="already recorded"):
        team_photos.record_consent(
            store, slot_id, "Kid One", "Guardian One", 1, "2027-02-01T10:00:00Z"
        )
    team_photos.record_consent(store, slot_id, "Kid Two", "Guardian Two", 0, "2027-02-01T09:00:00Z")
    with pytest.raises(ConflictError, match="needs 2 granted consents"):
        team_photos.mark_shot(store, slot_id)
    assert team_photos.slot_position(store, slot_id)["consent_shortfall"] == 2


def test_photo_sibling_pricing_and_payment(store: Store) -> None:
    assert team_photos.package_price_cents("framed", sibling=True) == 6_000
    _day_id, slot_id = _photo_day(store)
    for name in ("Kid One", "Kid Two", "Kid Three"):
        team_photos.record_consent(
            store, slot_id, name, f"Guardian {name}", 1, "2027-02-01T09:00:00Z"
        )
    assert team_photos.mark_shot(store, slot_id)["status"] == "shot"
    first = team_photos.place_order(
        store, slot_id, "Ana", "ana@example.com", "digital", "2027-02-06T10:00:00Z"
    )
    assert first["price_cents"] == 1_500
    second = team_photos.place_order(
        store, slot_id, "Ana", "ana@example.com", "framed", "2027-02-06T10:05:00Z"
    )
    assert second["price_cents"] == 6_000
    other = team_photos.place_order(
        store, slot_id, "Bo", "bo@example.com", "framed", "2027-02-06T10:10:00Z"
    )
    assert other["price_cents"] == 7_500
    oid = int(second["id"])
    with pytest.raises(ValidationError, match="exceeds the price"):
        team_photos.pay_order(store, oid, 6_001)
    team_photos.pay_order(store, oid, 2_000)
    paid = team_photos.pay_order(store, oid, 4_000)
    assert paid["status"] == "paid"
    delivered = store.transition("photo_orders", oid, "delivered")
    assert delivered["status"] == "delivered"


def test_wifi_extend_voucher_within_cap(store: Store) -> None:
    voucher = guest_wifi.issue_voucher(
        store, "JK90-LM12", "basic", "2027-01-10T09:00:00Z", "2027-01-17T09:00:00Z"
    )
    vid = int(voucher["id"])
    with pytest.raises(ValidationError, match="later than the current"):
        guest_wifi.extend_voucher(store, vid, "2027-01-16T09:00:00Z")
    with pytest.raises(ValidationError, match="at most 30 days"):
        guest_wifi.extend_voucher(store, vid, "2027-02-15T09:00:00Z")
    extended = guest_wifi.extend_voucher(store, vid, "2027-01-25T09:00:00Z")
    assert extended["expires_at"] == "2027-01-25T09:00:00Z"


def test_equipment_lease_term_late_fee_and_deposit(store: Store) -> None:
    from rinkline import equipment_lease

    assert equipment_lease.late_fee_cents(9_000, 5) == 1_500
    item = equipment_lease.add_item(store, "GOAL-1", "Spare goal", "goals", 9_000, 20_000)
    lease = equipment_lease.create_lease(
        store,
        int(item["id"]),
        "Rinkline U14",
        "coach@example.com",
        "2027-01-15T09:00:00Z",
        "2027-03-16T09:00:00Z",
    )
    # One day into the third month bills three whole months.
    assert lease["rent_due_cents"] == 27_000
    lid = int(lease["id"])
    with pytest.raises(ConflictError, match="leased"):
        equipment_lease.create_lease(
            store,
            int(item["id"]),
            "Other Club",
            "other@example.com",
            "2027-01-15T09:00:00Z",
            "2027-02-15T09:00:00Z",
        )
    with pytest.raises(ValidationError, match="exceeds the lease total"):
        equipment_lease.pay_lease(store, lid, "2027-01-16T09:00:00Z", 47_001, "operator-one")
    equipment_lease.pay_lease(store, lid, "2027-01-16T09:00:00Z", 47_000, "operator-one")
    assert equipment_lease.lease_position(store, lid)["outstanding_cents"] == 0
    returned = equipment_lease.return_lease(
        store, lid, "2027-03-21T09:00:00Z", "damaged", 8_000, "operator-one"
    )
    assert returned["days_late"] == 5
    assert returned["late_fee_cents"] == 1_500
    assert returned["deposit_refund_cents"] == 10_500
    assert returned["amount_owed_cents"] == 0
    assert store.get("lease_items", int(item["id"]))["status"] == "maintenance"
