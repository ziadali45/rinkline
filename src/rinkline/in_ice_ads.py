"""In-ice advertising: logos frozen under the surface.

Rules unique to this slice:
- A logo lives between ice layers: it is installed during a build
  at a stated depth in millimetres, sealed by flood layers above
  it, and priced by area in exact cents per square metre per
  month. The operator never types the price; area times rate
  times whole months is computed and stored.
- Placement is positional: centre ice, faceoff circles, blue
  lines, goal creases, and neutral zones each hold a stated
  number of logos at once. Installing past the zone capacity is
  refused, because the second centre-ice logo is under the
  first one.
- A logo cannot be installed on ice thinner than 25 mm (the
  build must carry it) nor sealed with fewer than three flood
  layers; both are refused with the numbers named.
- Removal happens at a melt-out: the logo is retired with the
  melt date and the condition found, and its contract ends that
  day. Mid-season removal is refused — the ice does not open
  for a sponsor dispute.
- Sponsor names are on the ice for everyone to see, so the logo
  list is viewer-safe. Money, contracts, and the summary need a
  manager; installation and sealing need an operator.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

ZONES = ("centre_ice", "faceoff_circle", "blue_line", "goal_crease", "neutral_zone")
ZONE_CAPACITY = {
    "centre_ice": 1,
    "faceoff_circle": 4,
    "blue_line": 2,
    "goal_crease": 2,
    "neutral_zone": 6,
}
RATE_CENTS_PER_SQM_MONTH = 9_000
MIN_BUILD_THICKNESS_MM = 25
MIN_SEAL_LAYERS = 3
REMOVAL_CONDITIONS = ("intact", "faded", "torn", "water_damaged")


def logo_price_cents(area_tenths_sqm: int, months: int) -> int:
    """Area times rate times whole months, exact cents."""
    if area_tenths_sqm < 1:
        raise ValidationError("area_tenths_sqm must be at least 1")
    if not 1 <= months <= 24:
        raise ValidationError("months must be 1-24")
    return area_tenths_sqm * RATE_CENTS_PER_SQM_MONTH * months // 10


def zone_capacity(zone: str) -> int:
    """How many live logos a zone holds at once."""
    try:
        return ZONE_CAPACITY[zone]
    except KeyError:
        raise ValidationError(f"zone must be one of {ZONES}: {zone!r}") from None


def _validate_install(store: Store, values: Record) -> None:
    if int(values["build_thickness_mm"]) < MIN_BUILD_THICKNESS_MM:
        raise ValidationError(
            f"build thickness {values['build_thickness_mm']} mm is under "
            f"the {MIN_BUILD_THICKNESS_MM} mm minimum"
        )
    expected = logo_price_cents(int(values["area_tenths_sqm"]), int(values["months"]))
    if int(values["price_cents"]) != expected:
        raise ValidationError(f"price_cents must be the computed {expected}")
    if "id" not in values:
        live = store.count(
            "in_ice_logos", {"zone": values["zone"], "status": "installed"}
        ) + store.count("in_ice_logos", {"zone": values["zone"], "status": "sealed"})
        if live >= zone_capacity(str(values["zone"])):
            raise ConflictError(f"zone {values['zone']} already holds {live} logos")


LOGO_SPEC = spec(
    "in_ice_logos",
    sponsor_name=text(max_length=80),
    zone=text(choices=ZONES),
    area_tenths_sqm=count(minimum=1, maximum=2_000),
    months=count(minimum=1, maximum=24),
    price_cents=money(),
    build_thickness_mm=count(minimum=1, maximum=200),
    depth_mm=count(minimum=1, maximum=100),
    installed_at=stamp(),
    seal_layers=count(maximum=50, default=0),
    removed_at=stamp(required=False),
    removal_condition=text(choices=("", *REMOVAL_CONDITIONS), required=False, default=""),
    status=status("installed", ("installed", "sealed", "removed", "void")),
    transitions={"installed": ("sealed", "void"), "sealed": ("removed",)},
    validate=_validate_install,
)

SEAL_SPEC = spec(
    "logo_seal_layers",
    logo_id=ref(),
    sealed_at=stamp(),
    layers=count(minimum=1, maximum=50),
    flood_litres=count(maximum=100_000, default=0),
    operator_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

INSPECTION_SPEC = spec(
    "logo_inspections",
    logo_id=ref(),
    inspected_at=stamp(),
    clarity_pct=count(maximum=100),
    inspector_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (LOGO_SPEC, SEAL_SPEC, INSPECTION_SPEC)}


# -- service layer ---------------------------------------------------
def install_logo(
    store: Store,
    sponsor_name: str,
    zone: str,
    area_tenths_sqm: int,
    months: int,
    build_thickness_mm: int,
    depth_mm: int,
    installed_at: str,
) -> Record:
    """Install at a build; price and zone capacity are computed."""
    parse_ts(installed_at, "installed_at")
    entry = store.create(
        "in_ice_logos",
        {
            "sponsor_name": sponsor_name,
            "zone": zone,
            "area_tenths_sqm": area_tenths_sqm,
            "months": months,
            "price_cents": logo_price_cents(area_tenths_sqm, months),
            "build_thickness_mm": build_thickness_mm,
            "depth_mm": depth_mm,
            "installed_at": installed_at,
        },
    )
    entry["zone_capacity"] = zone_capacity(zone)
    return entry


def seal_logo(
    store: Store, logo_id: int, sealed_at: str, layers: int, flood_litres: int, operator_name: str
) -> Record:
    """Seal under flood layers; fewer than three is not sealed."""
    parse_ts(sealed_at, "sealed_at")
    if layers < MIN_SEAL_LAYERS:
        raise ValidationError(f"sealing needs at least {MIN_SEAL_LAYERS} flood layers")
    with store.transaction():
        logo = store.get("in_ice_logos", logo_id)
        if logo["status"] != "installed":
            raise ConflictError(f"logo #{logo_id} is {logo['status']}")
        entry = store.create(
            "logo_seal_layers",
            {
                "logo_id": logo_id,
                "sealed_at": sealed_at,
                "layers": layers,
                "flood_litres": flood_litres,
                "operator_name": operator_name,
            },
        )
        store.transition("in_ice_logos", logo_id, "sealed", {"seal_layers": layers})
    entry["logo_status"] = "sealed"
    return entry


def remove_logo(store: Store, logo_id: int, removed_at: str, condition: str) -> Record:
    """Remove at a melt-out, with the condition found recorded."""
    if condition not in REMOVAL_CONDITIONS:
        raise ValidationError(f"condition must be one of {REMOVAL_CONDITIONS}: {condition!r}")
    logo = store.get("in_ice_logos", logo_id)
    if logo["status"] != "sealed":
        raise ConflictError(f"logo #{logo_id} is {logo['status']}; only a sealed logo melts out")
    if parse_ts(removed_at, "removed_at") <= parse_ts(str(logo["installed_at"])):
        raise ValidationError("removed_at must be after installation")
    return store.transition(
        "in_ice_logos",
        logo_id,
        "removed",
        {"removed_at": removed_at, "removal_condition": condition},
    )


def record_inspection(
    store: Store, logo_id: int, inspected_at: str, clarity_pct: int, inspector_name: str
) -> Record:
    """Inspect clarity through the ice, exact percent."""
    parse_ts(inspected_at, "inspected_at")
    logo = store.get("in_ice_logos", logo_id)
    if logo["status"] not in ("installed", "sealed"):
        raise ConflictError(f"logo #{logo_id} is {logo['status']}")
    entry = store.create(
        "logo_inspections",
        {
            "logo_id": logo_id,
            "inspected_at": inspected_at,
            "clarity_pct": clarity_pct,
            "inspector_name": inspector_name,
        },
    )
    entry["readable"] = clarity_pct >= 60
    return entry


def ice_ads_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Installations, sealed value, zones, and clarity."""
    return {
        "installed": store.count_between("in_ice_logos", "installed_at", start, end),
        "contract_value_cents": store.sum_between(
            "in_ice_logos", "price_cents", "installed_at", start, end
        ),
        "live_by_zone": {
            zone: store.count("in_ice_logos", {"zone": zone, "status": "sealed"})
            + store.count("in_ice_logos", {"zone": zone, "status": "installed"})
            for zone in ZONES
        },
        "seal_events": store.count_between("logo_seal_layers", "sealed_at", start, end),
        "flood_litres": store.sum_between(
            "logo_seal_layers", "flood_litres", "sealed_at", start, end
        ),
        "inspections": store.count_between("logo_inspections", "inspected_at", start, end),
        "removed": store.count_between(
            "in_ice_logos", "installed_at", start, end, {"status": "removed"}
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    zones=ZONES,
    zone_capacity=dict(ZONE_CAPACITY),
    rate_cents_per_sqm_month=RATE_CENTS_PER_SQM_MONTH,
    min_build_thickness_mm=MIN_BUILD_THICKNESS_MM,
    min_seal_layers=MIN_SEAL_LAYERS,
)
list_logos = commands.lister("in_ice_logos", order="zone", filters=("zone", "status"))
install = commands.delegate(
    install_logo,
    "sponsor_name",
    "zone",
    "area_tenths_sqm:int",
    "months:int",
    "build_thickness_mm:int",
    "depth_mm:int",
    "installed_at",
)
seal = commands.delegate(
    seal_logo, "logo_id:int", "sealed_at", "layers:int", "flood_litres:int=0", "operator_name"
)
remove = commands.delegate(remove_logo, "id:int", "removed_at", "condition")
inspect = commands.delegate(
    record_inspection, "logo_id:int", "inspected_at", "clarity_pct:int", "inspector_name"
)
summary = commands.delegate(ice_ads_summary, "window")

COMMANDS = commands.registry(
    "iceads",
    ("catalogue", "Zones, capacities, rate.", catalogue),
    ("logos", "In-ice logos.", list_logos),
    ("install", "Install a logo at a build (manager).", install),
    ("seal", "Seal a logo under flood layers.", seal),
    ("inspect", "Inspect logo clarity.", inspect),
    ("remove", "Remove at melt-out (manager).", remove),
    ("summary", "In-ice ads summary (manager).", summary),
)
