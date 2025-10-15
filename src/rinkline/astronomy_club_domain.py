"""Domain layer for the astronomy club: telescopes, nights, and specs.

Split from ``astronomy_club_services`` so the declarative half
reads separately from the transactional service functions;
``astronomy_club`` wires the CLI. Apertures and focal lengths are
whole millimetres, magnitudes whole tenths, moon and cloud shares
basis points, and money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points

TELESCOPE_KINDS = ("refractor", "reflector", "catadioptric", "dobsonian")
TELESCOPE_STATUSES = ("available", "on_loan", "maintenance", "retired")
NIGHT_STATUSES = ("scheduled", "held", "clouded_out", "cancelled")
OBJECT_KINDS = ("planet", "nebula", "galaxy", "cluster", "double_star", "comet", "moon")
OBSERVER_STATUSES = ("active", "suspended", "left")
LOAN_STATUSES = ("on_loan", "returned", "overdue")
MAX_NIGHT_MINUTES = 720
GO_CLOUD_BP = 4_000
GO_MOON_BP = 8_500
MAX_USEFUL_MAGNIFICATION_PER_MM = 2


def magnification(focal_mm: int, eyepiece_mm: int) -> int:
    """Magnification from telescope and eyepiece focal lengths."""
    if focal_mm < 1 or eyepiece_mm < 1:
        raise ValidationError("focal lengths must be positive")
    return focal_mm // eyepiece_mm


def exit_pupil_tenths_mm(aperture_mm: int, magnification_value: int) -> int:
    """Exit pupil in tenths of a millimetre at a magnification."""
    if aperture_mm < 1 or magnification_value < 1:
        raise ValidationError("aperture and magnification must be positive")
    return aperture_mm * 10 // magnification_value


def max_useful_magnification(aperture_mm: int) -> int:
    """Highest useful magnification: twice the aperture in mm."""
    if aperture_mm < 1:
        raise ValidationError("aperture_mm must be positive")
    return aperture_mm * MAX_USEFUL_MAGNIFICATION_PER_MM


def limiting_magnitude_tenths(aperture_mm: int, bortle: int) -> int:
    """Faintest visible magnitude in tenths, aperture and sky.

    The club chart: a 100mm glass under a middling sky reaches
    magnitude 12.0, each doubling of aperture gains 1.5, and each
    Bortle step brighter than 5 loses half a magnitude.
    """
    if aperture_mm < 1:
        raise ValidationError("aperture_mm must be positive")
    if not 1 <= bortle <= 9:
        raise ValidationError("bortle must sit 1-9")
    doublings = 0
    size = 100
    while size * 2 <= aperture_mm:
        size *= 2
        doublings += 1
    return 120 + doublings * 15 - (bortle - 5) * 5


def night_go(cloud_bp: int, moon_bp: int, wind_kmh: int) -> bool:
    """Go/no-go bar for an observing night from stated weather."""
    for name, value in (("cloud_bp", cloud_bp), ("moon_bp", moon_bp)):
        if not 0 <= value <= 10_000:
            raise ValidationError(f"{name} must sit 0-10000")
    if wind_kmh < 0:
        raise ValidationError("wind_kmh must not be negative")
    return cloud_bp <= GO_CLOUD_BP and moon_bp <= GO_MOON_BP and wind_kmh <= 40


def loan_fee_cents(nights: int, aperture_mm: int) -> int:
    """Telescope loan fee by nights and aperture class."""
    if nights < 1 or aperture_mm < 1:
        raise ValidationError("nights and aperture_mm must be positive")
    per_night = 500 if aperture_mm < 150 else 900 if aperture_mm < 250 else 1_400
    return nights * per_night


def seeing_class(seeing_tenths: int) -> str:
    """Seeing class from a tenths-of-arcsecond measurement."""
    if seeing_tenths < 1:
        raise ValidationError("seeing_tenths must be positive")
    if seeing_tenths <= 15:
        return "excellent"
    if seeing_tenths <= 25:
        return "good"
    if seeing_tenths <= 40:
        return "fair"
    return "poor"


def _check_night(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "observing night")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_NIGHT_MINUTES:
        raise ValidationError(f"an observing night runs at most {MAX_NIGHT_MINUTES} minutes")
    expected = night_go(int(values["cloud_bp"]), int(values["moon_bp"]), int(values["wind_kmh"]))
    if bool(values["go"]) != expected:
        raise ValidationError(f"go must be the computed {1 if expected else 0}")


def _check_observation(store: Store, values: Record) -> None:
    night = store.get("astro_nights", int(values["night_id"]))
    telescope = store.get("astro_telescopes", int(values["telescope_id"]))
    eyepiece = store.get("astro_eyepieces", int(values["eyepiece_id"]))
    expected = magnification(int(telescope["focal_mm"]), int(eyepiece["focal_mm"]))
    require_computed(values, "magnification", expected)
    if expected > max_useful_magnification(int(telescope["aperture_mm"])):
        raise ValidationError(
            f"magnification {expected} passes the useful limit "
            f"{max_useful_magnification(int(telescope['aperture_mm']))}"
        )
    limit = limiting_magnitude_tenths(int(telescope["aperture_mm"]), int(night["bortle"]))
    if int(values["magnitude_tenths"]) > limit:
        raise ValidationError(
            f"magnitude {values['magnitude_tenths']} is past this glass's limit {limit}"
        )
    if creating(values) and night["status"] not in ("scheduled", "held"):
        raise ConflictError(f"observing night is {night['status']}")


def _check_loan(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    due = parse_ts(str(values["due_at"]), "due_at")
    require_order(starts, due, "telescope loan")
    nights = max(1, (due.date() - starts.date()).days)
    telescope = store.get("astro_telescopes", int(values["telescope_id"]))
    expected = loan_fee_cents(nights, int(telescope["aperture_mm"]))
    require_computed(values, "fee_cents", expected)
    if not creating(values):
        return
    observer = store.get("astro_observers", int(values["observer_id"]))
    if observer["status"] != "active":
        raise ConflictError(f"observer is {observer['status']}")
    if telescope["status"] != "available":
        raise ConflictError(f"telescope {telescope['code']!r} is {telescope['status']}")
    held = store.count(
        "astro_loans", {"observer_id": observer["id"], "status": ("on_loan", "overdue")}
    )
    if held >= 2:
        raise ConflictError("one observer borrows at most two telescopes")


TELESCOPE_SPEC = spec(
    "astro_telescopes",
    code=text(max_length=20),
    kind=text(choices=TELESCOPE_KINDS),
    aperture_mm=count(minimum=40, maximum=1_000),
    focal_mm=count(minimum=200, maximum=10_000),
    serviced_at=stamp(),
    status=status("available", TELESCOPE_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_loan", "maintenance", "retired"),
        "on_loan": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)

EYEPIECE_SPEC = spec(
    "astro_eyepieces",
    code=text(max_length=20),
    focal_mm=count(minimum=3, maximum=60),
    field_degrees=count(minimum=30, maximum=120),
    status=status("available", ("available", "retired")),
    unique=("code",),
    transitions={"available": ("retired",), "retired": ("available",)},
)

OBSERVER_SPEC = spec(
    "astro_observers",
    name=text(),
    email=email("email"),
    joined_at=stamp(),
    status=status("active", OBSERVER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

NIGHT_SPEC = spec(
    "astro_nights",
    title=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    site_label=text(max_length=60),
    bortle=count(minimum=1, maximum=9),
    cloud_bp=count(minimum=0, maximum=10_000),
    moon_bp=count(minimum=0, maximum=10_000),
    wind_kmh=count(minimum=0, maximum=200),
    go=count(minimum=0, maximum=1, default=0),
    status=status("scheduled", NIGHT_STATUSES),
    transitions={
        "scheduled": ("held", "clouded_out", "cancelled"),
        "held": ("clouded_out",),
    },
    validate=_check_night,
)

OBSERVATION_SPEC = recorded_spec(
    "astro_observations",
    night_id=ref(),
    telescope_id=ref(),
    eyepiece_id=ref(),
    observer_id=ref(),
    object_name=text(max_length=60),
    object_kind=text(choices=OBJECT_KINDS),
    magnitude_tenths=count(minimum=-130, maximum=250),
    magnification=count(minimum=1, maximum=2_000),
    seeing_tenths=count(minimum=1, maximum=100),
    observed_at=stamp(),
    validate=_check_observation,
)

LOAN_SPEC = spec(
    "astro_loans",
    telescope_id=ref(),
    observer_id=ref(),
    starts_at=stamp(),
    due_at=stamp(),
    fee_cents=money(),
    status=status("on_loan", LOAN_STATUSES),
    transitions={"on_loan": ("returned", "overdue"), "overdue": ("returned",)},
    validate=_check_loan,
)

SPECS = specs_of(
    TELESCOPE_SPEC, EYEPIECE_SPEC, OBSERVER_SPEC, NIGHT_SPEC, OBSERVATION_SPEC, LOAN_SPEC
)
