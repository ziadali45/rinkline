"""Domain layer for the pottery studio: kilns, cones, shrinkage, specs.

Split from ``pottery_studio_services`` so the declarative half
reads separately from the transactional service functions;
``pottery_studio`` wires the CLI. Weights are whole grams, shelf
space is whole square centimetres, shrinkage and crack shares are
basis points, and money is integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

CLAYS = ("earthenware", "stoneware", "porcelain", "raku", "paper_clay")
# Linear shrinkage from wet to fired, basis points of the wet size:
# porcelain moves most, raku clay is built to barely move at all.
SHRINKAGE_BP = {
    "earthenware": 600,
    "stoneware": 1_200,
    "porcelain": 1_500,
    "raku": 400,
    "paper_clay": 800,
}
# Orton-style cone to peak temperature in whole Celsius, the
# studio's firing chart stated once for quotes and validation.
CONE_CELSIUS = {"022": 600, "06": 998, "04": 1_063, "6": 1_222, "10": 1_305}
FIRING_KINDS = ("bisque", "glaze", "raku", "lustre")
KILN_STATUSES = ("in_service", "out_of_service", "retired")
FIRING_STATUSES = ("scheduled", "firing", "cooling", "complete", "cancelled")
PIECE_STATUSES = ("wet", "bisque_fired", "glazed", "fired", "collected", "cracked")
GLAZE_STATUSES = ("available", "depleted", "retired")
MAX_FIRING_MINUTES = 2_880
SHELF_CLEARANCE_CM2 = 25


def cone_celsius(cone: str) -> int:
    """Peak temperature a cone bends at, whole Celsius."""
    if cone not in CONE_CELSIUS:
        raise ValidationError(f"cone must be one of {', '.join(CONE_CELSIUS)}: {cone!r}")
    return CONE_CELSIUS[cone]


def fired_size_mm(clay: str, wet_mm: int) -> int:
    """Fired size from wet size after the clay's shrinkage."""
    if clay not in SHRINKAGE_BP:
        raise ValidationError(f"clay must be one of {', '.join(CLAYS)}: {clay!r}")
    if wet_mm < 1:
        raise ValidationError("wet_mm must be positive")
    return wet_mm * (10_000 - SHRINKAGE_BP[clay]) // 10_000


def wet_size_mm(clay: str, fired_mm: int) -> int:
    """Wet size to throw for a wanted fired size, rounded up."""
    if clay not in SHRINKAGE_BP:
        raise ValidationError(f"clay must be one of {', '.join(CLAYS)}: {clay!r}")
    if fired_mm < 1:
        raise ValidationError("fired_mm must be positive")
    keep = 10_000 - SHRINKAGE_BP[clay]
    return -(-fired_mm * 10_000 // keep)


def piece_footprint_cm2(diameter_cm: int) -> int:
    """Shelf space a round piece claims, clearance included."""
    if diameter_cm < 1:
        raise ValidationError("diameter_cm must be positive")
    return diameter_cm * diameter_cm + SHELF_CLEARANCE_CM2


def glaze_grams_needed(area_cm2: int, coats: int) -> int:
    """Dry glaze grams for a surface: two grams per coat per 10cm2."""
    if area_cm2 < 1 or coats < 1:
        raise ValidationError("area_cm2 and coats must be positive")
    return -(-area_cm2 * coats * 2 // 10)


def firing_fee_cents(weight_grams: int, cone: str, kind: str) -> int:
    """Firing fee by weight, hotter cones and raku costing more."""
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    if kind not in FIRING_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(FIRING_KINDS)}")
    per_kg = 300 + cone_celsius(cone) // 10
    if kind == "raku":
        per_kg += 250
    return -(-weight_grams * per_kg // 1_000)


def crack_basis_points(cracked: int, fired: int) -> int:
    """Cracked share of fired pieces, exact basis points."""
    return basis_points(cracked, fired, "fired pieces")


def _check_firing(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "firing")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_FIRING_MINUTES:
        raise ValidationError(f"a firing runs at most {MAX_FIRING_MINUTES} minutes")
    kiln = store.get("pottery_kilns", int(values["kiln_id"]))
    if cone_celsius(str(values["cone"])) > int(kiln["max_celsius"]):
        raise ValidationError(
            f"cone {values['cone']} peaks past kiln {kiln['code']!r} at {kiln['max_celsius']}C"
        )
    if not creating(values):
        return
    if kiln["status"] != "in_service":
        raise ConflictError(f"kiln {kiln['code']!r} is {kiln['status']}")
    clash = store.overlapping("pottery_firings", starts, ends, where={"kiln_id": kiln["id"]})
    if clash is not None:
        raise ConflictError(f"kiln {kiln['code']!r} already fires then")


def _check_load(store: Store, values: Record) -> None:
    firing = store.get("pottery_firings", int(values["firing_id"]))
    piece = store.get("pottery_pieces", int(values["piece_id"]))
    kiln = store.get("pottery_kilns", int(firing["kiln_id"]))
    expected_fee = firing_fee_cents(
        int(piece["weight_grams"]), str(firing["cone"]), str(firing["kind"])
    )
    require_computed(values, "fee_cents", expected_fee)
    if not creating(values):
        return
    if firing["status"] not in ("scheduled", "firing"):
        raise ConflictError(f"firing is {firing['status']}")
    wanted = "wet" if firing["kind"] == "bisque" else "glazed"
    if piece["status"] != wanted:
        raise ConflictError(
            f"a {firing['kind']} firing takes {wanted} pieces, not {piece['status']}"
        )
    loaded = store.list("pottery_loads", where={"firing_id": firing["id"], "status": "recorded"})
    used = sum(
        piece_footprint_cm2(int(store.get("pottery_pieces", int(row["piece_id"]))["diameter_cm"]))
        for row in loaded
    )
    claim = piece_footprint_cm2(int(piece["diameter_cm"]))
    if used + claim > int(kiln["shelf_cm2"]):
        raise ConflictError(
            f"kiln shelf holds {kiln['shelf_cm2']}cm2; {used} loaded, piece claims {claim}"
        )
    if any(int(row["piece_id"]) == int(piece["id"]) for row in loaded):
        raise ConflictError("piece is already loaded in this firing")


def _check_glaze_use(store: Store, values: Record) -> None:
    piece = store.get("pottery_pieces", int(values["piece_id"]))
    glaze = store.get("pottery_glazes", int(values["glaze_id"]))
    expected = glaze_grams_needed(int(values["area_cm2"]), int(values["coats"]))
    if int(values["grams"]) != expected:
        raise ValidationError(f"grams must be the computed {expected}")
    if not creating(values):
        return
    if piece["status"] != "bisque_fired":
        raise ConflictError(f"piece is {piece['status']}; glaze goes on bisque")
    used = store.sum_field(
        "pottery_glaze_uses", "grams", {"glaze_id": glaze["id"], "status": "recorded"}
    )
    if used + expected > int(glaze["stock_grams"]):
        raise ConflictError(
            f"glaze {glaze['code']!r} holds {glaze['stock_grams']}g; {used}g already used"
        )


KILN_SPEC = spec(
    "pottery_kilns",
    code=text(max_length=20),
    name=text(max_length=60),
    shelf_cm2=count(minimum=100, maximum=1_000_000),
    max_celsius=count(minimum=600, maximum=1_400),
    serviced_at=stamp(),
    status=status("in_service", KILN_STATUSES),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
)

FIRING_SPEC = spec(
    "pottery_firings",
    kiln_id=ref(),
    kind=text(choices=FIRING_KINDS),
    cone=text(choices=tuple(CONE_CELSIUS)),
    starts_at=stamp(),
    ends_at=stamp(),
    operator_name=text(),
    status=status("scheduled", FIRING_STATUSES),
    transitions={
        "scheduled": ("firing", "cancelled"),
        "firing": ("cooling",),
        "cooling": ("complete",),
    },
    validate=_check_firing,
)

PIECE_SPEC = spec(
    "pottery_pieces",
    maker_name=text(),
    maker_email=email("maker_email"),
    clay=text(choices=CLAYS),
    description=text(max_length=120),
    weight_grams=count(minimum=10, maximum=50_000),
    diameter_cm=count(minimum=1, maximum=120),
    height_mm=count(minimum=1, maximum=2_000),
    made_at=stamp(),
    status=status("wet", PIECE_STATUSES),
    transitions={
        "wet": ("bisque_fired", "cracked"),
        "bisque_fired": ("glazed", "cracked"),
        "glazed": ("fired", "cracked"),
        "fired": ("collected",),
    },
)

LOAD_SPEC = recorded_spec(
    "pottery_loads",
    firing_id=ref(),
    piece_id=ref(),
    fee_cents=money(),
    validate=_check_load,
)

GLAZE_SPEC = spec(
    "pottery_glazes",
    code=text(max_length=20),
    name=text(max_length=60),
    colour=text(max_length=40),
    stock_grams=count(minimum=0, maximum=1_000_000),
    food_safe=flag(),
    status=status("available", GLAZE_STATUSES),
    unique=("code",),
    transitions={"available": ("depleted", "retired"), "depleted": ("available", "retired")},
)

GLAZE_USE_SPEC = recorded_spec(
    "pottery_glaze_uses",
    piece_id=ref(),
    glaze_id=ref(),
    area_cm2=count(minimum=1, maximum=100_000),
    coats=count(minimum=1, maximum=6),
    grams=count(minimum=1, maximum=100_000),
    validate=_check_glaze_use,
)

SPECS = specs_of(KILN_SPEC, FIRING_SPEC, PIECE_SPEC, LOAD_SPEC, GLAZE_SPEC, GLAZE_USE_SPEC)
