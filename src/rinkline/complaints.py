"""Complaints: acknowledgement, investigation, resolution.

Rules unique to this slice:
- Every complaint is acknowledged within one working day and
  answered within a severity clock: safety complaints in 48
  hours, service in five days, minor in ten. The deadlines are
  computed from the received timestamp and stored, so an overdue
  complaint is a query, not an opinion.
- A complaint about a named staff member cannot be investigated
  by that member or their recorded line manager; the investigator
  is named on the investigation row and the conflict is refused.
- Compensation is exact cents capped by severity (safety 50,000,
  service 20,000, minor 5,000); a goodwill gesture above the cap
  needs a new policy, not a bigger number typed here.
- Closing a complaint requires a resolution outcome and the
  complainant told: the told-at timestamp is part of the close,
  and closing before telling is refused.
- Complainant names, contact details, and staff named are
  sensitive: manager-only throughout.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.complaints_domain import ACK_HOURS as ACK_HOURS
from rinkline.complaints_domain import CATEGORIES as CATEGORIES
from rinkline.complaints_domain import COMPENSATION_CAP_CENTS as COMPENSATION_CAP_CENTS
from rinkline.complaints_domain import COMPLAINT_SPEC as COMPLAINT_SPEC
from rinkline.complaints_domain import INVESTIGATION_SPEC as INVESTIGATION_SPEC
from rinkline.complaints_domain import OUTCOMES as OUTCOMES
from rinkline.complaints_domain import RESOLUTION_SPEC as RESOLUTION_SPEC
from rinkline.complaints_domain import RESPONSE_HOURS as RESPONSE_HOURS
from rinkline.complaints_domain import SEVERITIES as SEVERITIES
from rinkline.complaints_domain import SPECS as SPECS
from rinkline.complaints_domain import compensation_cap as compensation_cap
from rinkline.complaints_domain import response_deadline as response_deadline
from rinkline.complaints_services import acknowledge as acknowledge
from rinkline.complaints_services import complaints_summary as complaints_summary
from rinkline.complaints_services import investigate as investigate
from rinkline.complaints_services import overdue_complaints as overdue_complaints
from rinkline.complaints_services import resolve as resolve

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    severities=SEVERITIES,
    categories=CATEGORIES,
    response_hours=RESPONSE_HOURS,
    compensation_cap_cents=COMPENSATION_CAP_CENTS,
    ack_hours=ACK_HOURS,
)
list_complaints = commands.lister(
    "complaints", order="received_at", filters=("status", "severity", "category")
)
show_complaint = commands.shower("complaints")
record = commands.creator(
    "complaints",
    (
        "complainant_name",
        "contact_email",
        "received_at",
        "category",
        "severity",
        "summary",
        "staff_named",
    ),
)
list_investigations = commands.lister(
    "complaint_investigations", order="started_at", int_filters=("complaint_id",)
)
list_resolutions = commands.lister(
    "complaint_resolutions", order="resolved_at", int_filters=("complaint_id",)
)


ack = commands.delegate(acknowledge, "id:int", "acknowledged_at")


investigate_cmd = commands.delegate(
    investigate,
    "complaint_id:int",
    "investigator_name",
    "line_manager_name?",
    "started_at",
)


resolve_cmd = commands.delegate(
    resolve,
    "complaint_id:int",
    "resolved_at",
    "outcome",
    "compensation_cents:int=0",
    "complainant_told_at",
    "@actor",
)


overdue = commands.delegate(overdue_complaints, "at:date")


summary = commands.delegate(complaints_summary, "window")


COMMANDS = commands.registry(
    "complaints",
    ("catalogue", "Severities, clocks, compensation caps.", catalogue),
    ("record", "Record a complaint (manager).", record),
    ("list", "Complaint register (manager).", list_complaints),
    ("show", "Show one complaint (manager).", show_complaint),
    ("ack", "Acknowledge a complaint (manager).", ack),
    ("investigate", "Open an investigation (manager).", investigate_cmd),
    ("investigations", "Investigation register (manager).", list_investigations),
    ("resolve", "Resolve and close (manager).", resolve_cmd),
    ("resolutions", "Resolution register (manager).", list_resolutions),
    ("overdue", "Complaints past deadline (manager).", overdue),
    ("summary", "Complaint summary over a window (manager).", summary),
)
