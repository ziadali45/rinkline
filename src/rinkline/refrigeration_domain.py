"""Domain layer for refrigeration.

Constants and rules: plant thresholds, reading and
acknowledgement validators, and specs.

Split from ``refrigeration`` so the declarative half reads separately
from the service and CLI half; ``refrigeration`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.refrigeration_energy import classify, energy_rate_kw
from rinkline.store import Field, Record, Spec, Store, ref, stamp, status, text


def _previous_reading(store: Store, sheet_id: int) -> Record | None:
    """The sheet's newest reading, fetched with LIMIT 1 in SQL.

    Insert validation needs only the predecessor; loading the
    whole history per insert made recording quadratic.
    """
    return store.latest("energy_readings", where={"sheet_id": sheet_id}, order="recorded_at")


def _validate_reading(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    previous = _previous_reading(store, int(values["sheet_id"]))
    rate: float | None = None
    if previous is not None:
        if str(values["recorded_at"]) <= str(previous["recorded_at"]):
            raise ValidationError(
                f"recorded_at must be after the previous reading {previous['recorded_at']}"
            )
        if float(values["meter_kwh"]) < float(previous["meter_kwh"]):
            raise ValidationError(
                f"meter_kwh went backwards ({previous['meter_kwh']} -> {values['meter_kwh']})"
            )
        rate = energy_rate_kw(previous, values)
    level, reasons = classify(
        float(values["brine_temp_c"]),
        float(values["ice_temp_c"]),
        float(values["compressor_load_pct"]),
        rate,
    )
    values["status"] = level
    values["alert_reason"] = "; ".join(reasons)


READING_SPEC = Spec(
    table="energy_readings",
    fields=(
        ref("sheet_id"),
        stamp("recorded_at"),
        Field("brine_temp_c", "float", minimum=-30, maximum=10),
        Field("ice_temp_c", "float", minimum=-15, maximum=10),
        Field("ambient_temp_c", "float", minimum=-20, maximum=45),
        Field("compressor_load_pct", "float", minimum=0, maximum=100),
        Field("meter_kwh", "float", minimum=0),
        status("ok", ("ok", "warning", "critical")),
        text("alert_reason", 500, required=False, default=""),
    ),
    transitions={
        "ok": ("warning", "critical"),
        "warning": ("ok", "critical"),
        "critical": ("ok", "warning"),
    },
    before_create=_validate_reading,
)


def _validate_ack(store: Store, values: Record) -> None:
    reading = store.get("energy_readings", int(values["reading_id"]))
    if int(reading["sheet_id"]) != int(values["sheet_id"]):
        raise ValidationError("sheet_id does not match the reading's sheet")
    if reading["status"] == "ok":
        raise ConflictError(f"reading #{reading['id']} is ok; nothing to acknowledge")
    if parse_ts(str(values["acknowledged_at"]), "acknowledged_at") < parse_ts(
        str(reading["recorded_at"])
    ):
        raise ValidationError("acknowledged_at is before the reading was recorded")
    open_acks = store.list(
        "alert_acknowledgements",
        where={"reading_id": reading["id"], "status": ("acknowledged", "escalated")},
        limit=1,
    )
    if open_acks:
        other = open_acks[0]
        raise ConflictError(
            f"reading #{reading['id']} already acknowledged by {other['acknowledged_by']!r}"
        )


ACK_SPEC = Spec(
    table="alert_acknowledgements",
    fields=(
        ref("reading_id"),
        ref("sheet_id"),
        text("acknowledged_by"),
        stamp("acknowledged_at"),
        text("note", 300, required=False, default=""),
        status("acknowledged", ("acknowledged", "escalated", "resolved")),
        stamp("resolved_at", required=False),
    ),
    transitions={"acknowledged": ("escalated", "resolved"), "escalated": ("resolved",)},
    before_create=_validate_ack,
)

SPECS = {spec.table: spec for spec in (READING_SPEC, ACK_SPEC)}
