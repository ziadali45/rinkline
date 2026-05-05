"""Domain layer for chemicals.

Constants and rules: compatibility and dilution rules, issue validators, and specs.

Split from ``chemicals`` so the declarative half reads separately
from the service and CLI half; ``chemicals`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text
from rinkline.store_spec import specs_of

HAZARD_CLASSES = (
    "acid",
    "alkali",
    "oxidiser",
    "flammable",
    "toxic",
    "corrosive",
    "environmental",
    "general",
)
INCOMPATIBLE = {
    "acid": ("alkali", "oxidiser"),
    "alkali": ("acid",),
    "oxidiser": ("flammable", "acid"),
    "flammable": ("oxidiser",),
    "toxic": (),
    "corrosive": ("flammable",),
    "environmental": (),
    "general": (),
}


def compatible(first: str, second: str) -> bool:
    """True when two hazard classes may share a storage zone."""
    if first not in INCOMPATIBLE or second not in INCOMPATIBLE:
        raise ValidationError(f"unknown hazard class {first!r} or {second!r}")
    return second not in INCOMPATIBLE[first] and first not in INCOMPATIBLE[second]


def stock_for_dilution(
    batch_litres_tenths: int, stock_pct_tenths: int, working_pct_tenths: int
) -> int:
    """Stock tenths needed to make a batch at working concentration."""
    if working_pct_tenths < 1 or stock_pct_tenths <= working_pct_tenths:
        raise ValidationError("stock must be stronger than the working concentration")
    needed = -(-batch_litres_tenths * working_pct_tenths // stock_pct_tenths)
    if needed > batch_litres_tenths:
        raise ValidationError("dilution needs more stock than the batch size")
    return needed


def _validate_chemical(store: Store, values: Record) -> None:
    zone = str(values["zone"])
    for other in store.list("chemical_stock", where={"zone": zone}):
        if other["id"] == values.get("id") or other["status"] != "stored":
            continue
        if not compatible(str(values["hazard_class"]), str(other["hazard_class"])):
            raise ConflictError(
                f"{values['hazard_class']} cannot share zone {zone} "
                f"with {other['hazard_class']} ({other['name']})"
            )
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["received_at"])):
        raise ValidationError("chemical expires_at must be after received_at")


def _validate_issue(store: Store, values: Record) -> None:
    chemical = store.get("chemical_stock", int(values["chemical_id"]))
    if chemical["status"] != "stored" and "id" not in values:
        raise ConflictError(f"chemical {chemical['name']} is {chemical['status']}")
    if parse_ts(str(values["issued_at"])) >= parse_ts(str(chemical["expires_at"])):
        raise ValidationError("expired chemical cannot be issued")
    if parse_ts(str(values["issued_at"])) > parse_ts(str(chemical["sds_review_at"])):
        raise ValidationError("safety data sheet review is overdue; cannot issue")


CHEMICAL_SPEC = Spec(
    table="chemical_stock",
    fields=(
        text("name", max_length=80),
        text("hazard_class", choices=HAZARD_CLASSES),
        text("zone", max_length=30),
        count("litres_tenths", maximum=1_000_000, default=0),
        count("concentration_pct_tenths", minimum=1, maximum=1000),
        text("sds_ref", max_length=60),
        stamp("sds_review_at"),
        stamp("received_at"),
        stamp("expires_at"),
        status("stored", ("stored", "quarantined", "disposed")),
    ),
    transitions={"stored": ("quarantined", "disposed"), "quarantined": ("stored", "disposed")},
    validate=_validate_chemical,
)

ISSUE_SPEC = Spec(
    table="chemical_issues",
    fields=(
        ref("chemical_id"),
        stamp("issued_at"),
        text("issued_to", max_length=60),
        text("purpose", max_length=80),
        count("litres_tenths", minimum=1, maximum=1_000_000),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_issue,
)

SPILL_SPEC = Spec(
    table="chemical_spills",
    fields=(
        ref("chemical_id"),
        stamp("spilled_at"),
        count("litres_tenths", minimum=1, maximum=1_000_000),
        text("reported_by", max_length=60),
        text("cleanup", max_length=200, required=False, default=""),
        stamp("closed_at", required=False),
        status("open", ("open", "closed")),
    ),
    transitions={"open": ("closed",)},
)

SPECS = specs_of(CHEMICAL_SPEC, ISSUE_SPEC, SPILL_SPEC)
