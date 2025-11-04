"""Photography club: cameras, lenses, outings, entries, prints.

Rules unique to this slice:
- A camera's crop factor is fixed by its sensor and a lens runs
  only on a body sharing its mount, so the register cannot pair
  glass with a body it cannot physically join.
- Outing fees scale by member tier and capacity counts live
  bookings; a member holds one place per outing and at most
  four live competition entries.
- Judges mark composition, technical, and impact out of ten;
  the weighted score and the entry's mean across judges are
  computed, never chosen. Print cost follows area and paper.
- Member names and emails are sensitive: registers, positions,
  leaderboard, and summary need a manager. Booking, submitting,
  judging, and printing are operator work; catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.photography_club_domain import (
    BOOKING_SPEC,
    CAMERA_SPEC,
    CATEGORIES,
    CROP_TENTHS,
    ENTRY_SPEC,
    LENS_SPEC,
    MEMBER_SPEC,
    MEMBER_TIERS,
    MOUNTS,
    OUTING_SPEC,
    PAPERS,
    PRINT_SPEC,
    SCORE_SPEC,
    SENSORS,
    SPECS,
    basis_points,
    crop_tenths,
    effective_focal_mm,
    exposure_stops,
    grams_from_kg,
    hyperfocal_mm,
    megapixels_needed,
    outing_fee_cents,
    print_cost_cents,
    weighted_score_bp,
)
from rinkline.photography_club_services import (
    book_outing,
    cancel_booking,
    check_in_booking,
    collect_print,
    judge_entry,
    leaderboard,
    loan_camera,
    member_position,
    order_print,
    outing_position,
    outings_due,
    photography_summary,
    quote_photography,
    return_camera,
    submit_entry,
)

__all__ = [
    "BOOKING_SPEC",
    "CAMERA_SPEC",
    "CATEGORIES",
    "CROP_TENTHS",
    "ENTRY_SPEC",
    "LENS_SPEC",
    "MEMBER_SPEC",
    "MEMBER_TIERS",
    "MOUNTS",
    "OUTING_SPEC",
    "PAPERS",
    "PRINT_SPEC",
    "SCORE_SPEC",
    "SENSORS",
    "SPECS",
    "basis_points",
    "book_outing",
    "cancel_booking",
    "check_in_booking",
    "collect_print",
    "crop_tenths",
    "effective_focal_mm",
    "exposure_stops",
    "grams_from_kg",
    "hyperfocal_mm",
    "judge_entry",
    "leaderboard",
    "loan_camera",
    "megapixels_needed",
    "member_position",
    "order_print",
    "outing_fee_cents",
    "outing_position",
    "outings_due",
    "photography_summary",
    "print_cost_cents",
    "quote_photography",
    "return_camera",
    "submit_entry",
    "weighted_score_bp",
]

# -- CLI layer -------------------------------------------------------
photo_catalogue = commands.catalogue_of(categories=CATEGORIES, papers=PAPERS)
photo_quote = commands.calculator(
    quote_photography,
    "focal_mm:int",
    "sensor",
    "aperture_tenths:int",
    "width_mm:int",
    "height_mm:int",
)
photo_cameras = commands.lister("photo_cameras", order="code", filters=("sensor", "status"))
photo_camera_add = commands.creator(
    "photo_cameras", ("code", "make", "model", "sensor", "mount", "crop_tenths", "megapixels")
)
photo_camera_loan = commands.delegate(loan_camera, "camera_id:int")
photo_camera_return = commands.delegate(return_camera, "camera_id:int")
photo_lenses = commands.lister(
    "photo_lenses", order="code", filters=("mount", "status"), int_filters=("camera_id",)
)
photo_lens_add = commands.creator(
    "photo_lenses", ("code", "camera_id", "mount", "focal_mm", "aperture_tenths", "weight_grams")
)
photo_members = commands.lister("photo_members", order="name", filters=("tier", "status"))
photo_member_add = commands.creator("photo_members", ("name", "email", "tier", "joined_at"))
photo_outings = commands.lister("photo_outings", order="starts_at", filters=("status",))
photo_outing_add = commands.creator(
    "photo_outings", ("title", "starts_at", "ends_at", "location", "capacity", "fee_cents")
)
photo_book = commands.delegate(book_outing, "outing_id:int", "member_id:int")
photo_booking_checkin = commands.delegate(check_in_booking, "booking_id:int")
photo_booking_cancel = commands.delegate(cancel_booking, "booking_id:int")
photo_bookings = commands.lister(
    "photo_bookings", order="id", filters=("status",), int_filters=("outing_id",)
)
photo_entry_submit = commands.delegate(
    submit_entry, "member_id:int", "title", "category", "submitted_at:datestr"
)
photo_entries = commands.lister(
    "photo_entries", order="submitted_at", filters=("category", "status")
)
photo_entry_judge = commands.delegate(
    judge_entry,
    "entry_id:int",
    "judge_name",
    "judged_at:datestr",
    "composition:int",
    "technical:int",
    "impact:int",
)
photo_print_order = commands.delegate(
    order_print, "entry_id:int", "ordered_at:datestr", "width_mm:int", "height_mm:int", "paper"
)
photo_print_collect = commands.delegate(collect_print, "print_id:int")
photo_prints = commands.lister("photo_prints", order="ordered_at", filters=("paper", "status"))
photo_outings_due = commands.delegate(outings_due, "at:date", "within_days:int=90")
photo_member_position = commands.delegate(member_position, "member_id:int")
photo_outing_position = commands.delegate(outing_position, "outing_id:int")
photo_leaderboard = commands.delegate(leaderboard, "category", "limit:int=10")
photo_summary_cmd = commands.delegate(photography_summary, "window")

COMMANDS = commands.registry(
    "photography",
    ("catalogue", "Categories and papers.", photo_catalogue),
    ("quote", "Effective focal length and print need.", photo_quote),
    ("cameras", "Camera register (manager).", photo_cameras),
    ("camera-add", "Add a camera body (manager).", photo_camera_add),
    ("camera-loan", "Loan a camera body.", photo_camera_loan),
    ("camera-return", "Return a loaned camera body.", photo_camera_return),
    ("lenses", "Lens register (manager).", photo_lenses),
    ("lens-add", "Add a lens (manager).", photo_lens_add),
    ("members", "Member register (manager).", photo_members),
    ("member-add", "Register a member (manager).", photo_member_add),
    ("outings", "Outing register (manager).", photo_outings),
    ("outing-add", "Add an outing (manager).", photo_outing_add),
    ("book", "Book an outing place.", photo_book),
    ("booking-checkin", "Check in an outing booking.", photo_booking_checkin),
    ("booking-cancel", "Cancel an outing booking.", photo_booking_cancel),
    ("bookings", "Booking register (manager).", photo_bookings),
    ("entry-submit", "Submit a competition entry.", photo_entry_submit),
    ("entries", "Entry register (manager).", photo_entries),
    ("entry-judge", "Record a judge's marks.", photo_entry_judge),
    ("print-order", "Order a print of an entry.", photo_print_order),
    ("print-collect", "Collect a printed order.", photo_print_collect),
    ("prints", "Print register (manager).", photo_prints),
    ("outings-due", "Outings starting soon (manager).", photo_outings_due),
    ("member-position", "One member's bookings and entries (manager).", photo_member_position),
    ("outing-position", "One outing's bookings (manager).", photo_outing_position),
    ("leaderboard", "Judged entries by score (manager).", photo_leaderboard),
    ("summary", "Photography summary over a window (manager).", photo_summary_cmd),
)
