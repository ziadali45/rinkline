"""Domain layer for the seed library: varieties, packets, and specs.

Split from ``seed_library_services`` so the declarative half
reads separately from the transactional service functions;
``seed_library`` wires the CLI. Seed weights are whole grams,
germination and viability shares basis points, and sowing
windows whole calendar months.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

FAMILIES = ("solanum", "legume", "brassica", "cucurbit", "allium", "root", "leaf", "herb")
# Viability lost per stored year, basis points of the fresh share:
# allium seed fades fast, brassica keeps for years.
VIABILITY_DECAY_BP_YEAR = {
    "solanum": 800,
    "legume": 600,
    "brassica": 400,
    "cucurbit": 500,
    "allium": 1_800,
    "root": 900,
    "leaf": 1_100,
    "herb": 1_000,
}
MEMBER_TIERS = ("borrower", "grower", "seed_saver")
BORROW_LIMITS = {"borrower": 5, "grower": 12, "seed_saver": 25}
VARIETY_STATUSES = ("available", "retired")
PACKET_STATUSES = ("available", "depleted", "expired", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
LOAN_STATUSES = ("borrowed", "returned", "written_off")
VIABILITY_FLOOR_BP = 5_000
RETURN_CREDIT_BP = 6_000


def viability_bp(family: str, fresh_bp: int, years_stored: int) -> int:
    """Viability after stored years at the family's decay rate."""
    if family not in VIABILITY_DECAY_BP_YEAR:
        raise ValidationError(f"family must be one of {', '.join(FAMILIES)}: {family!r}")
    if not 0 <= fresh_bp <= 10_000:
        raise ValidationError("fresh_bp must sit 0-10000")
    if years_stored < 0:
        raise ValidationError("years_stored must not be negative")
    decayed = fresh_bp - VIABILITY_DECAY_BP_YEAR[family] * years_stored
    return max(0, decayed)


def germination_bp(sprouted: int, sown: int) -> int:
    """Sprouted share of a germination test, exact basis points."""
    return basis_points(sprouted, sown, "seeds sown")


def sow_window_open(month: int, sow_from_month: int, sow_to_month: int) -> bool:
    """Whether a month sits in a sowing window, wrapping winter.

    A window from October to February wraps the year end; the
    wrap is stated here once so quotes and validation agree.
    """
    for name, value in (
        ("month", month),
        ("sow_from_month", sow_from_month),
        ("sow_to_month", sow_to_month),
    ):
        if not 1 <= value <= 12:
            raise ValidationError(f"{name} must sit 1-12")
    if sow_from_month <= sow_to_month:
        return sow_from_month <= month <= sow_to_month
    return month >= sow_from_month or month <= sow_to_month


def borrow_limit(tier: str) -> int:
    """Packets a member tier may hold borrowed at once."""
    if tier not in BORROW_LIMITS:
        raise ValidationError(f"tier must be one of {', '.join(MEMBER_TIERS)}: {tier!r}")
    return BORROW_LIMITS[tier]


def return_credit_grams(returned_grams: int, viability: int) -> int:
    """Credit grams for returned seed, scaled by its viability."""
    if returned_grams < 0:
        raise ValidationError("returned_grams must not be negative")
    if not 0 <= viability <= 10_000:
        raise ValidationError("viability must sit 0-10000")
    return returned_grams * viability // 10_000


def packets_from_harvest(harvest_grams: int, packet_grams: int) -> int:
    """Whole packets a seed harvest fills, remainder kept back."""
    if harvest_grams < 0 or packet_grams < 1:
        raise ValidationError("harvest_grams not negative, packet_grams positive")
    return harvest_grams // packet_grams


def _check_packet(store: Store, values: Record) -> None:
    variety = store.get("seed_varieties", int(values["variety_id"]))
    if creating(values) and variety["status"] != "available":
        raise ConflictError(f"variety is {variety['status']}")
    packed_year = int(values["packed_year"])
    if not 2000 <= packed_year <= 2100:
        raise ValidationError("packed_year must sit 2000-2100")


def _check_loan(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["borrowed_at"]), "borrowed_at")
    due = parse_ts(str(values["due_at"]), "due_at")
    require_order(starts, due, "seed loan")
    if not creating(values):
        return
    packet = store.get("seed_packets", int(values["packet_id"]))
    member = store.get("seed_members", int(values["member_id"]))
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    if packet["status"] != "available":
        raise ConflictError(f"packet is {packet['status']}")
    borrowed = store.sum_field(
        "seed_loans", "packets", {"packet_id": packet["id"], "status": "borrowed"}
    )
    if borrowed + int(values["packets"]) > int(packet["packets"]):
        raise ConflictError(f"packet holds {packet['packets']}; {borrowed} already borrowed")
    held = store.sum_field(
        "seed_loans", "packets", {"member_id": member["id"], "status": "borrowed"}
    )
    limit = borrow_limit(str(member["tier"]))
    if held + int(values["packets"]) > limit:
        raise ConflictError(f"member tier {member['tier']} borrows at most {limit} packets")


def _check_return(store: Store, values: Record) -> None:
    loan = store.get("seed_loans", int(values["loan_id"]))
    if int(values["returned_grams"]) < 0:
        raise ValidationError("returned_grams must not be negative")
    if creating(values) and loan["status"] != "borrowed":
        raise ConflictError(f"loan is {loan['status']}")


def _check_germination(store: Store, values: Record) -> None:
    store.get("seed_packets", int(values["packet_id"]))
    expected = germination_bp(int(values["sprouted"]), int(values["sown"]))
    require_computed(values, "germination_bp", expected)


VARIETY_SPEC = spec(
    "seed_varieties",
    code=text(max_length=20),
    name=text(max_length=60),
    family=text(choices=FAMILIES),
    sow_from_month=count(minimum=1, maximum=12),
    sow_to_month=count(minimum=1, maximum=12),
    packet_grams=count(minimum=1, maximum=1_000),
    status=status("available", VARIETY_STATUSES),
    unique=("code",),
    transitions={"available": ("retired",), "retired": ("available",)},
)

PACKET_SPEC = spec(
    "seed_packets",
    variety_id=ref(),
    packed_year=count(minimum=2000, maximum=2100),
    packets=count(minimum=0, maximum=100_000),
    fresh_viability_bp=count(minimum=0, maximum=10_000),
    donor_name=text(),
    status=status("available", PACKET_STATUSES),
    transitions={
        "available": ("depleted", "expired", "retired"),
        "depleted": ("available", "retired"),
        "expired": ("retired",),
    },
    validate=_check_packet,
)

MEMBER_SPEC = spec(
    "seed_members",
    name=text(),
    email=email("email"),
    tier=text(choices=MEMBER_TIERS),
    joined_at=stamp(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

LOAN_SPEC = spec(
    "seed_loans",
    packet_id=ref(),
    member_id=ref(),
    packets=count(minimum=1, maximum=100),
    borrowed_at=stamp(),
    due_at=stamp(),
    status=status("borrowed", LOAN_STATUSES),
    transitions={"borrowed": ("returned", "written_off")},
    validate=_check_loan,
)

RETURN_SPEC = recorded_spec(
    "seed_returns",
    loan_id=ref(),
    returned_at=stamp(),
    returned_grams=count(minimum=0, maximum=1_000_000),
    credit_grams=count(minimum=0, maximum=1_000_000, default=0),
    validate=_check_return,
)

GERMINATION_SPEC = recorded_spec(
    "seed_germination_tests",
    packet_id=ref(),
    tested_at=stamp(),
    tester_name=text(),
    sown=count(minimum=1, maximum=10_000),
    sprouted=count(minimum=0, maximum=10_000),
    germination_bp=count(minimum=0, maximum=10_000),
    validate=_check_germination,
)

SPECS = specs_of(VARIETY_SPEC, PACKET_SPEC, MEMBER_SPEC, LOAN_SPEC, RETURN_SPEC, GERMINATION_SPEC)
