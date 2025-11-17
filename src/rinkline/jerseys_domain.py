"""Domain layer for jerseys: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

GARMENTS = ("home_jersey", "away_jersey", "practice_jersey", "socks", "shell_pants")
SIZES = ("youth_s", "youth_m", "youth_l", "adult_s", "adult_m", "adult_l", "adult_xl", "goalie")
CONDITIONS = ("good", "worn", "torn", "stained", "lost")
DAMAGE_FEE_CENTS = {"good": 0, "worn": 0, "torn": 2_500, "stained": 1_000, "lost": 10_000}
LATE_FEE_CENTS_PER_DAY = 200
DEFAULT_DEPOSIT_CENTS = 5_000


def settlement_cents(deposit_cents: int, due_at: str, returned_at: str, condition: str) -> Record:
    """Exact deposit settlement: late fee plus damage, capped."""
    if condition not in DAMAGE_FEE_CENTS:
        raise ValidationError(f"unknown condition {condition!r}")
    late_days = max((parse_ts(returned_at, "returned_at") - parse_ts(due_at)).days, 0)
    late_fee = late_days * LATE_FEE_CENTS_PER_DAY
    damage = DAMAGE_FEE_CENTS[condition]
    charged = min(deposit_cents, late_fee + damage)
    return {
        "late_days": late_days,
        "late_fee_cents": late_fee,
        "damage_fee_cents": damage,
        "charged_cents": charged,
        "refund_cents": deposit_cents - charged,
    }


def _validate_item(store: Store, values: Record) -> None:
    if values["status"] == "retired":
        return
    for other in store.list("kit_items", where={"team_name": values["team_name"]}):
        if other["id"] == values.get("id") or other["status"] == "retired":
            continue
        if other["garment"] == values["garment"] and int(other["number"]) == int(values["number"]):
            raise ConflictError(
                f"{values['team_name']} already has a live {values['garment']} "
                f"numbered {values['number']}"
            )


def _validate_issue(store: Store, values: Record) -> None:
    item = store.get("kit_items", int(values["item_id"]))
    if "id" not in values and item["status"] != "available":
        raise ConflictError(f"garment #{item['id']} is {item['status']}")
    if parse_ts(str(values["due_at"])) <= parse_ts(str(values["issued_at"])):
        raise ValidationError("due_at must be after issued_at")
    if values["status"] == "returned" and not values.get("returned_at"):
        raise ValidationError("returned issues need returned_at")


def _validate_batch(_store: Store, values: Record) -> None:
    if int(values["pieces_returned"]) > int(values["pieces_sent"]):
        raise ValidationError("laundry cannot return more pieces than it took")
    if values["status"] == "returned" and not values.get("returned_at"):
        raise ValidationError("returned batches need returned_at")


ITEM_SPEC = Spec(
    table="kit_items",
    fields=(
        text("team_name", max_length=60),
        text("garment", choices=GARMENTS),
        text("size", choices=SIZES),
        count("number", minimum=1, maximum=99),
        text("condition", choices=CONDITIONS, default="good"),
        status("available", ("available", "issued", "laundry", "repair", "lost", "retired")),
    ),
    transitions={
        "available": ("issued", "laundry", "repair", "retired"),
        "issued": ("available", "laundry", "repair", "lost"),
        "laundry": ("available", "repair", "retired"),
        "repair": ("available", "retired"),
        "lost": ("retired",),
    },
    validate=_validate_item,
)

ISSUE_SPEC = Spec(
    table="kit_issues",
    fields=(
        ref("item_id"),
        text("player_name", max_length=80),
        stamp("issued_at"),
        stamp("due_at"),
        stamp("returned_at", required=False),
        money("deposit_cents", default=DEFAULT_DEPOSIT_CENTS),
        text("return_condition", choices=("", *CONDITIONS), required=False, default=""),
        money("charged_cents", default=0),
        money("refund_cents", default=0),
        status("issued", ("issued", "returned", "lost")),
    ),
    transitions={"issued": ("returned", "lost")},
    validate=_validate_issue,
)

BATCH_SPEC = Spec(
    table="laundry_batches",
    fields=(
        stamp("sent_at"),
        stamp("returned_at", required=False),
        count("pieces_sent", minimum=1, maximum=10_000),
        count("pieces_returned", maximum=10_000, default=0),
        money("cost_cents", default=0),
        text("vendor", max_length=60),
        status("sent", ("sent", "returned")),
    ),
    transitions={"sent": ("returned",)},
    validate=_validate_batch,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, ISSUE_SPEC, BATCH_SPEC)}
