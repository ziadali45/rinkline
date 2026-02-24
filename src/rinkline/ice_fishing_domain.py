"""Domain layer for ice_fishing.

Constants and rules: ice-thickness safety lines, species bag
limits and minimum lengths in millimetres, exact entry fees,
catch points from whole grams, validators, and specs. The
transactional half lives in ``ice_fishing_services``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of

CATEGORIES = ("adult", "junior", "family")
ZONES = ("north", "south", "east", "west")
SPECIES = ("perch", "pike", "trout", "walleye", "burbot")
# Ice in millimetres a derby needs before anyone drills: a lone
# angler, a drilled field of holes, and a crowd on the ice.
MIN_ICE_MM = 100
FIELD_ICE_MM = 150
CROWD_ICE_MM = 200
FEE_CENTS = {"adult": 2_500, "junior": 800, "family": 4_000}
# Fish one angler may weigh per species, and the shortest fish
# of that species the scales accept, in millimetres.
BAG_LIMIT = {"perch": 10, "pike": 2, "trout": 4, "walleye": 4, "burbot": 3}
MIN_LENGTH_MM = {"perch": 150, "pike": 500, "trout": 250, "walleye": 350, "burbot": 300}
# A catch heavier than this needs a named verifier before it
# can score; the line sits per species, in whole grams.
VERIFY_ABOVE_GRAMS = {
    "perch": 800,
    "pike": 6_000,
    "trout": 2_500,
    "walleye": 3_500,
    "burbot": 2_000,
}
MAX_CATCH_GRAMS = 15_000
HEAVIEST_COUNTED = 3


def _species(species: str) -> str:
    if species not in SPECIES:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}")
    return species


def entry_fee_cents(category: str) -> int:
    """Exact derby entry fee by category."""
    try:
        return FEE_CENTS[category]
    except KeyError:
        raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}") from None


def ice_verdict(ice_thickness_mm: int, anglers: int) -> str:
    """``unsafe``, ``field``, or ``crowd`` from thickness and load.

    Below the lone-angler line nothing opens; a drilled field
    wants the middle line, and a crowd of fifty or more wants
    the thickest ice the club will stand a derby on.
    """
    if ice_thickness_mm < 0 or anglers < 0:
        raise ValidationError("ice thickness and anglers cannot be negative")
    if ice_thickness_mm < MIN_ICE_MM:
        return "unsafe"
    if anglers >= 50 and ice_thickness_mm < CROWD_ICE_MM:
        return "unsafe"
    if ice_thickness_mm < FIELD_ICE_MM:
        return "field"
    return "crowd" if ice_thickness_mm >= CROWD_ICE_MM else "field"


def catch_points(species: str, weight_grams: int, length_mm: int) -> int:
    """Points one verified catch scores, exact from grams and length."""
    _species(species)
    if weight_grams < 1 or weight_grams > MAX_CATCH_GRAMS:
        raise ValidationError("weight_grams sits outside the scales' range")
    if length_mm < MIN_LENGTH_MM[species]:
        raise ValidationError(
            f"a {species} under {MIN_LENGTH_MM[species]} mm goes back, not on the board"
        )
    return weight_grams + length_mm


def needs_verifier(species: str, weight_grams: int) -> bool:
    """Whether a catch is heavy enough to need a named verifier."""
    return weight_grams > VERIFY_ABOVE_GRAMS[_species(species)]


def bag_room(species: str, already_weighed: int) -> int:
    """Places left in one angler's bag for this species."""
    if already_weighed < 0:
        raise ValidationError("already_weighed cannot be negative")
    return max(0, BAG_LIMIT[_species(species)] - already_weighed)


def prize_split_cents(pot_cents: int) -> tuple[int, int, int]:
    """First, second, and third shares of a prize pot, exact cents.

    Shares run fifty, thirty, and twenty percent; the rounding
    remainder lands on first place so the three shares always
    sum back to the pot the desk collected.
    """
    if pot_cents < 0:
        raise ValidationError("pot_cents cannot be negative")
    second = pot_cents * 30 // 100
    third = pot_cents * 20 // 100
    return (pot_cents - second - third, second, third)


def _check_derby(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    if ends <= starts:
        raise ValidationError("ends_at must sit after starts_at")
    if int(values["ice_thickness_mm"]) < MIN_ICE_MM:
        raise ValidationError(f"ice under {MIN_ICE_MM} mm holds no derby, measured or hoped")


def _check_entry(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["category"])))
    if creating(values):
        derby = store.get("ice_fishing_derbies", int(values["derby_id"]))
        if derby["status"] not in ("planned", "open"):
            raise ConflictError(f"derby {derby['code']} is {derby['status']}")
        same = store.count(
            "ice_fishing_entries",
            {
                "derby_id": int(values["derby_id"]),
                "angler_name": values["angler_name"],
                "status": ("entered", "checked_in"),
            },
        )
        if same:
            raise ConflictError(f"{values['angler_name']} already entered {derby['code']}")


def _check_catch(store: Store, values: Record) -> None:
    species = _species(str(values["species"]))
    require_computed(
        values,
        "points",
        catch_points(species, int(values["weight_grams"]), int(values["length_mm"])),
    )
    if not creating(values):
        return
    entry = store.get("ice_fishing_entries", int(values["entry_id"]))
    derby = store.get("ice_fishing_derbies", int(entry["derby_id"]))
    caught = parse_ts(str(values["caught_at"]), "caught_at")
    if caught < parse_ts(str(derby["starts_at"])) or caught > parse_ts(str(derby["ends_at"])):
        raise ValidationError("caught_at sits outside the derby window")
    if (
        needs_verifier(species, int(values["weight_grams"]))
        and not str(values.get("verifier_name") or "").strip()
    ):
        raise ValidationError(f"a {species} this heavy needs a named verifier")
    weighed = store.count(
        "ice_fishing_catches",
        {
            "entry_id": int(values["entry_id"]),
            "species": species,
            "status": ("recorded", "verified"),
        },
    )
    if bag_room(species, weighed) == 0:
        raise ConflictError(f"bag limit for {species} is {BAG_LIMIT[species]}")


def hole_spacing_ok(spacing_mm: int, zone: str) -> bool:
    """Whether drilled holes sit far enough apart in a zone.

    Lines tangle under the ice long before anglers notice on
    top, so holes keep three metres in the busy north and
    south zones and two metres on the quieter east and west.
    """
    if zone not in ZONES:
        raise ValidationError(f"zone must be one of {', '.join(ZONES)}")
    if spacing_mm < 0:
        raise ValidationError("spacing_mm cannot be negative")
    return spacing_mm >= (3_000 if zone in ("north", "south") else 2_000)


def verified_share_bp(verified: int, recorded: int) -> int:
    """Verified share of weighed catches in basis points."""
    if verified < 0 or recorded < 0 or verified > recorded:
        raise ValidationError("verified must sit inside recorded catches")
    if recorded == 0:
        return 0
    return verified * 10_000 // recorded


DERBY_SPEC = spec(
    "ice_fishing_derbies",
    code=text(max_length=20),
    name=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    ice_thickness_mm=count(minimum=0, maximum=1_500),
    status=status("planned", ("planned", "open", "closed", "cancelled")),
    unique=("code",),
    transitions={
        "planned": ("open", "cancelled"),
        "open": ("closed", "cancelled"),
    },
    validate=_check_derby,
)


def _check_hole(store: Store, values: Record) -> None:
    if creating(values):
        same = store.count(
            "ice_fishing_holes",
            {
                "derby_id": int(values["derby_id"]),
                "hole_number": int(values["hole_number"]),
            },
        )
        if same:
            raise ConflictError(f"hole {values['hole_number']} already drilled for this derby")


HOLE_SPEC = spec(
    "ice_fishing_holes",
    derby_id=ref(),
    hole_number=count(minimum=1, maximum=1_000),
    zone=text(choices=ZONES),
    status=status("available", ("available", "occupied", "closed")),
    transitions={"available": ("occupied", "closed"), "occupied": ("available", "closed")},
    validate=_check_hole,
)
ENTRY_SPEC = spec(
    "ice_fishing_entries",
    derby_id=ref(),
    angler_name=text(max_length=80),
    category=text(choices=CATEGORIES),
    fee_cents=money(),
    hole_id=count(minimum=1, required=False),
    status=status("entered", ("entered", "checked_in", "withdrawn")),
    transitions={"entered": ("checked_in", "withdrawn")},
    validate=_check_entry,
)
CATCH_SPEC = spec(
    "ice_fishing_catches",
    entry_id=ref(),
    species=text(choices=SPECIES),
    weight_grams=count(minimum=1, maximum=MAX_CATCH_GRAMS),
    length_mm=count(minimum=1, maximum=2_000),
    caught_at=stamp(),
    verifier_name=text(max_length=80, required=False, default=""),
    points=count(minimum=0, maximum=20_000, default=0),
    status=status("recorded", ("recorded", "verified", "rejected")),
    transitions={"recorded": ("verified", "rejected")},
    validate=_check_catch,
)


def quote_ice_fishing(adults: int, juniors: int, families: int) -> Record:
    """Exact entry fees for a party, heads by category stated."""
    heads = {"adult": adults, "junior": juniors, "family": families}
    for category, count_heads in heads.items():
        if count_heads < 0:
            raise ValidationError(f"{category} heads cannot be negative")
    return {
        "heads": heads,
        "fee_cents": sum(heads[cat] * entry_fee_cents(cat) for cat in heads),
    }


SPECS = specs_of(DERBY_SPEC, HOLE_SPEC, ENTRY_SPEC, CATCH_SPEC)
