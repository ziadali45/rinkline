"""Viewer and operator commands: the non-sensitive surface.

Split from ``permissions`` so the commands anyone signed in may run
read separately from the manager/admin surface. Viewer commands
expose no personal data and move no money; operator commands run
the desk (bookings, payments in, safety records) but cannot read
registers of names or move money out.

Commands are grouped by noun, one explicit verb list per noun, so a
reviewer can see a slice's whole public surface at a glance. There
are no wildcards: every verb is named, and ``permissions`` expands
these groups into the flat map pinned against the registry.
"""

from __future__ import annotations

VIEWER_GROUPS: dict[str, str] = {
    "addons": "catalogue",
    "aed": "oxygen policy readiness units",
    "air": "alerts exposure latest list summary",
    "ammonia": "actions alerts calibration-due list summary",
    "boards": "expiring list occupancy quote show",
    "broadcast": "catalogue positions streams",
    "camps": "list quote show",
    "catering": "quote",
    "certifications": "requirements",
    "cleaning": "actions audits due latest zones",
    "coaches": "available",
    "concessions": "list",
    "contractors": "catalogue",
    "dropin": "list show",
    "fire": "alerts checks due list show",
    "fleet": "catalogue service-due vehicles",
    "foodsafety": "bands calibration-due latest points",
    "games": "list",
    "gear": "list quote",
    "groups": "quote",
    "ice-quality": "latest",
    "incidents": "list",
    "keys": "catalogue",
    "leagues": "list playoffs standings",
    "lessons": "list show",
    "lighting": "fittings overdue policy",
    "lockers": "occupancy quote",
    "maintenance": "list",
    "memberships": "plans",
    "officials": "catalogue",
    "panels": "catalogue due panels",
    "parking": "occupancy quote",
    "parties": "quote",
    "proshop": "list show",
    "refrigeration": "alerts exposure list summary",
    "rentals": "list recommend",
    "resurfacing": "due list show",
    "roof": "catalogue gutter-due urgent zones",
    "rooms": "list occupancy",
    "scoreboard": "catalogue displays playlist",
    "seating": "capacity catalogue sections",
    "security": "coverage policy",
    "sessions": "list show",
    "sharpening": "pass-quote quote",
    "sheets": "list show",
    "shifts": "coverage",
    "system": "health",
    "teams": "list",
    "tickets": "availability quote",
    "tournaments": "list show",
    "utilities": "catalogue latest meters",
    "volunteers": "duties",
    "waste": "catalogue diversion overdue streams",
    "water": "outlets overdue policy sentinels",
    "cash": "catalogue",
    "corporate": "catalogue",
    "dehumidifiers": "alerts catalogue dew-point latest units",
    "ice-contracts": "catalogue quote",
    "jerseys": "availability catalogue list",
    "loyalty": "catalogue quote",
    "permits": "catalogue expiring",
    "referrals": "catalogue",
    "season-passes": "catalogue products quote",
    "vending": "catalogue low-stock machines slots",
}


OPERATOR_GROUPS: dict[str, str] = {
    "addons": "cancel fulfil order",
    "aed": "check deploy restock",
    "air": "record",
    "ammonia": "act record",
    "boards": "cancel pay",
    "broadcast": "cancel finish go-live schedule",
    "camps": "cancel complete enrol pay",
    "catering": "amend book due fulfil pay",
    "certifications": "coach-status education-compliance education-record",
    "cleaning": "audit correct",
    "coaches": "availability-list",
    "concessions": "low-stock order orders receive refund restock sales sell",
    "contractors": "close permit",
    "dropin": "cancel check-in complete pay players register teams",
    "equipment": (
        "checkout inspect inspections inspections-due list overdue-returns return "
        "service service-due service-history show"
    ),
    "fire": "check service",
    "firstaid": "due expiring follow-up log low-stock supplies supply-restock sweep",
    "fittings": "due follow-up history list record",
    "fleet": "fill",
    "foodsafety": "calibrate record",
    "games": "forfeit record",
    "gear": "back-in-service hire hires lost maintenance overdue return",
    "giftcards": "history issue list redeem show topup transfer",
    "groups": "book check-in complete pay",
    "guests": "issue list redeem",
    "ice-quality": "check list",
    "incidents": "report resolve triage",
    "keys": "expire lost renew returned",
    "lessons": (
        "assess enrol milestone-record progress waitlist-accept waitlist-join "
        "waitlist-list waitlist-promote withdraw"
    ),
    "lighting": "test",
    "lockers": (
        "assign inspect inspections list maintenance overdue release renew "
        "transfer waitlist-accept waitlist-cancel waitlist-join waitlist-offer "
        "waitlist-position"
    ),
    "lost": "claim list report search sweep transfer transfers",
    "maintenance": "add assign complete start",
    "memberships": "add check check-in freeze list reminder-convert reminder-send show visits",
    "officials": "assign complete decline",
    "panels": "impact inspect",
    "parking": "enter exit permit permit-pay stays",
    "parties": "book complete confirm guests-add guests-rsvp pay",
    "players": "injure list register release return",
    "proshop": "low-stock restock sell warranty",
    "refrigeration": "ack-list acknowledge record",
    "rentals": "rent return",
    "resurfacing": "complete overdue plan start",
    "roof": "inspect leak",
    "rooms": "cancel check-in check-out no-show",
    "scoreboard": "aired cancel fault schedule",
    "seating": "fault",
    "security": "camera-add fault restore",
    "sessions": "admit",
    "sharpening": (
        "collect list order overdue pass-buy pass-list pass-redeem pass-show queue ready show start"
    ),
    "sheets": "resurface",
    "shifts": "add clock-in clock-out list no-show",
    "staff": "timeoff-cancel timeoff-request",
    "teams": "roster",
    "tickets": "cancel check-in order pay",
    "tournaments": "record",
    "utilities": "record",
    "volunteers": "assign cancel complete no-show",
    "waste": "collect",
    "water": "flush",
    "cash": "count",
    "corporate": "pay",
    "dehumidifiers": "record regen-complete regen-start",
    "ice-contracts": "book outcome pay",
    "jerseys": "issue return",
    "loyalty": "earn join redeem",
    "permits": "audit",
    "referrals": "code-create register",
    "season-passes": "scan sell",
    "vending": "fault sell",
}
