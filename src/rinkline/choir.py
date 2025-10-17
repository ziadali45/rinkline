"""Choir: singers, rehearsals, pieces, and performances.

Rules unique to this slice:
- A singer joins only over the part's audition bar: three
  quarters of the written range and half the sight-reading marks.
- Performance eligibility is attendance: three quarters of held
  rehearsals, counted in SQL, never by loading the register.
- Programme positions and pieces are unique per concert, length
  counts applause gaps and the interval, and the ticket fee
  follows programme shape exactly.
- Singer names, emails, and attendance are sensitive: registers,
  eligibility, positions, and the summary need a manager. Marking
  attendance and issuing copies are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.choir_domain import (
    PART_RANGE_SEMITONES,
    PERFORMANCE_SPEC,
    PIECE_LANGUAGES,
    PIECE_SPEC,
    REHEARSAL_SPEC,
    SINGER_SPEC,
    SPECS,
    VOICE_PARTS,
    attendance_basis_points,
    audition_passes,
    balance_basis_points,
    basis_points,
    performance_eligible,
    programme_seconds,
    ticket_fee_cents,
    weakest_part,
)
from rinkline.choir_services import (
    add_programme_piece,
    choir_balance,
    choir_summary,
    issue_copy,
    mark_attendance,
    performance_position,
    quote_choir,
    register_singer,
    return_copy,
    singer_eligibility,
)

__all__ = [
    "PART_RANGE_SEMITONES",
    "PERFORMANCE_SPEC",
    "PIECE_LANGUAGES",
    "PIECE_SPEC",
    "REHEARSAL_SPEC",
    "SINGER_SPEC",
    "SPECS",
    "VOICE_PARTS",
    "add_programme_piece",
    "attendance_basis_points",
    "audition_passes",
    "balance_basis_points",
    "basis_points",
    "choir_balance",
    "choir_summary",
    "issue_copy",
    "mark_attendance",
    "performance_eligible",
    "performance_position",
    "programme_seconds",
    "quote_choir",
    "register_singer",
    "return_copy",
    "singer_eligibility",
    "ticket_fee_cents",
    "weakest_part",
]

# -- CLI layer -------------------------------------------------------
choir_catalogue = commands.catalogue_of(parts=VOICE_PARTS, languages=PIECE_LANGUAGES)
choir_quote = commands.calculator(
    quote_choir, "base_cents:int", "pieces:int", "interval:flag", "piece_seconds:int"
)
choir_singers = commands.lister("choir_singers", order="name", filters=("part", "status"))
choir_singer_add = commands.delegate(
    register_singer,
    "name",
    "email",
    "part",
    "range_semitones:int",
    "sight_reading_bp:int",
    "joined_at:datestr",
)
choir_rehearsals = commands.lister("choir_rehearsals", order="starts_at", filters=("status",))
choir_rehearsal_add = commands.creator(
    "choir_rehearsals", ("title", "starts_at", "ends_at", "venue_label", "conductor_name")
)
choir_rehearsal_held = commands.transitioner("choir_rehearsals", "held")
choir_attendance_mark = commands.delegate(
    mark_attendance, "rehearsal_id:int", "singer_id:int", "present:flag"
)
choir_eligibility = commands.delegate(singer_eligibility, "singer_id:int")
choir_pieces = commands.lister("choir_pieces", order="title", filters=("language", "status"))
choir_piece_add = commands.creator(
    "choir_pieces",
    ("title", "composer", "language", "duration_seconds", "difficulty", "copies"),
)
choir_performances = commands.lister("choir_performances", order="starts_at", filters=("status",))
choir_performance_add = commands.creator(
    "choir_performances",
    ("title", "starts_at", "venue_label", "base_ticket_cents", "interval"),
)
choir_programme_add = commands.delegate(
    add_programme_piece, "performance_id:int", "piece_id:int", "position:int"
)
choir_copy_issue = commands.delegate(
    issue_copy, "piece_id:int", "singer_id:int", "issued_at:datestr"
)
choir_copy_return = commands.delegate(return_copy, "issue_id:int")
choir_balance_cmd = commands.delegate(choir_balance)
choir_position = commands.delegate(performance_position, "performance_id:int")
choir_summary_cmd = commands.delegate(choir_summary, "window")

COMMANDS = commands.registry(
    "choir",
    ("catalogue", "Voice parts and piece languages.", choir_catalogue),
    ("quote", "Ticket fee and programme length.", choir_quote),
    ("singers", "Singer register (manager).", choir_singers),
    ("singer-add", "Register a singer (manager).", choir_singer_add),
    ("rehearsals", "Rehearsal register (manager).", choir_rehearsals),
    ("rehearsal-add", "Schedule a rehearsal (manager).", choir_rehearsal_add),
    ("rehearsal-held", "Mark a rehearsal held.", choir_rehearsal_held),
    ("attendance-mark", "Mark attendance.", choir_attendance_mark),
    ("eligibility", "One singer's eligibility (manager).", choir_eligibility),
    ("pieces", "Piece library (manager).", choir_pieces),
    ("piece-add", "Add a piece (manager).", choir_piece_add),
    ("performances", "Performance register (manager).", choir_performances),
    ("performance-add", "Schedule a performance (manager).", choir_performance_add),
    ("programme-add", "Add a programme piece (manager).", choir_programme_add),
    ("copy-issue", "Issue a music copy.", choir_copy_issue),
    ("copy-return", "Return a music copy.", choir_copy_return),
    ("balance", "Voice balance (manager).", choir_balance_cmd),
    ("position", "One performance's programme (manager).", choir_position),
    ("summary", "Choir summary over a window (manager).", choir_summary_cmd),
)
