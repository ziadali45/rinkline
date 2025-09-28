"""Repair cafe: sessions, repairers, queued items, jobs, and parts.

Rules unique to this slice:
- A session holds bench turns of forty-five minutes; the queue
  refuses past that count and one owner queues at most two items.
- A job starts only when the repairer's skill matches the item
  category, insurance covers the whole session, the bench is
  free, and the repairer has no other job in progress.
- Parts fit only during a repair, stock is counted live across
  every fitting, and the last part depletes the shelf row.
- Finishing a job totals its parts, moves the item to fixed or
  unfixable, and states carbon saved in whole grams by category.
- Owner and repairer names and donations are sensitive:
  registers, positions, and the summary need a manager. Job
  starts, finishes, part fitting, and collection are operator
  work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.repair_cafe_services import CARBON_SAVED_BASIS_POINTS as CARBON_SAVED_BASIS_POINTS
from rinkline.repair_cafe_services import ITEM_SPEC as ITEM_SPEC
from rinkline.repair_cafe_services import ITEM_STATUSES as ITEM_STATUSES
from rinkline.repair_cafe_services import JOB_OUTCOMES as JOB_OUTCOMES
from rinkline.repair_cafe_services import JOB_SPEC as JOB_SPEC
from rinkline.repair_cafe_services import JOB_STATUSES as JOB_STATUSES
from rinkline.repair_cafe_services import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.repair_cafe_services import PART_SPEC as PART_SPEC
from rinkline.repair_cafe_services import PART_STATUSES as PART_STATUSES
from rinkline.repair_cafe_services import PART_USE_SPEC as PART_USE_SPEC
from rinkline.repair_cafe_services import REPAIRER_SPEC as REPAIRER_SPEC
from rinkline.repair_cafe_services import REPAIRER_STATUSES as REPAIRER_STATUSES
from rinkline.repair_cafe_services import SESSION_SPEC as SESSION_SPEC
from rinkline.repair_cafe_services import SESSION_STATUSES as SESSION_STATUSES
from rinkline.repair_cafe_services import SKILLS as SKILLS
from rinkline.repair_cafe_services import SLOT_MINUTES as SLOT_MINUTES
from rinkline.repair_cafe_services import SPECS as SPECS
from rinkline.repair_cafe_services import basis_points as basis_points
from rinkline.repair_cafe_services import carbon_saved_grams as carbon_saved_grams
from rinkline.repair_cafe_services import finish_job as finish_job
from rinkline.repair_cafe_services import grams_from_kg as grams_from_kg
from rinkline.repair_cafe_services import queue_wait_minutes as queue_wait_minutes
from rinkline.repair_cafe_services import quote_repair as quote_repair
from rinkline.repair_cafe_services import register_item as register_item
from rinkline.repair_cafe_services import repair_summary as repair_summary
from rinkline.repair_cafe_services import repairers_due as repairers_due
from rinkline.repair_cafe_services import restock_part as restock_part
from rinkline.repair_cafe_services import session_position as session_position
from rinkline.repair_cafe_services import session_slots as session_slots
from rinkline.repair_cafe_services import start_job as start_job
from rinkline.repair_cafe_services import success_basis_points as success_basis_points
from rinkline.repair_cafe_services import suggested_donation_cents as suggested_donation_cents
from rinkline.repair_cafe_services import use_part as use_part

# -- CLI layer -------------------------------------------------------
repair_catalogue = commands.catalogue_of(
    skills=SKILLS,
    slot_minutes=SLOT_MINUTES,
    job_outcomes=JOB_OUTCOMES,
)
repair_quote = commands.calculator(
    quote_repair, "category", "weight_grams:int", "parts_cents:int", "labour_minutes:int"
)
repair_sessions = commands.lister("cafe_sessions", order="starts_at", filters=("status",))
repair_session_add = commands.creator(
    "cafe_sessions", ("title", "site_label", "starts_at", "ends_at", "benches")
)
repair_repairers = commands.lister("cafe_repairers", order="name", filters=("skill", "status"))
repair_repairer_add = commands.creator(
    "cafe_repairers", ("name", "email", "skill", "insured_until")
)
repair_item_add = commands.delegate(
    register_item,
    "session_id:int",
    "owner_name",
    "owner_email",
    "category",
    "description",
    "weight_grams:int",
)
repair_items = commands.lister(
    "cafe_items", order="id", filters=("category", "status"), int_filters=("session_id",)
)
repair_job_start = commands.delegate(
    start_job, "item_id:int", "repairer_id:int", "bench:int", "started_at:datestr"
)
repair_jobs = commands.lister(
    "cafe_jobs", order="started_at", filters=("outcome", "status"), int_filters=("item_id",)
)
repair_job_finish = commands.delegate(
    finish_job,
    "id:int",
    "finished_at:datestr",
    "outcome",
    "labour_minutes:int",
    "donation_cents:int",
)
repair_item_collect = commands.transitioner("cafe_items", "collected")
repair_parts = commands.lister("cafe_parts", order="code", filters=("status",))
repair_part_add = commands.creator(
    "cafe_parts", ("code", "name", "stock", "unit_cost_cents", "weight_grams")
)
repair_part_use = commands.delegate(use_part, "job_id:int", "part_id:int", "quantity:int")
repair_part_uses = commands.lister(
    "cafe_part_uses", order="id", filters=("status",), int_filters=("job_id",)
)
repair_part_restock = commands.delegate(restock_part, "id:int", "quantity:int")
repair_repairers_due = commands.delegate(repairers_due, "at:date", "within_days:int=30")
repair_position = commands.delegate(session_position, "session_id:int")
repair_summary_cmd = commands.delegate(repair_summary, "window")

COMMANDS = commands.registry(
    "repaircafe",
    ("catalogue", "Repair skills and slot minutes.", repair_catalogue),
    ("quote", "Donation suggestion and carbon saved.", repair_quote),
    ("sessions", "Session register (manager).", repair_sessions),
    ("session-add", "Schedule a repair session (manager).", repair_session_add),
    ("repairers", "Repairer register (manager).", repair_repairers),
    ("repairer-add", "Register a repairer (manager).", repair_repairer_add),
    ("item-add", "Queue an item (manager).", repair_item_add),
    ("items", "Item register (manager).", repair_items),
    ("job-start", "Start a repair job.", repair_job_start),
    ("jobs", "Job register (manager).", repair_jobs),
    ("job-finish", "Finish a repair job.", repair_job_finish),
    ("item-collect", "Collect a finished item.", repair_item_collect),
    ("parts", "Parts register (manager).", repair_parts),
    ("part-add", "Add a spare part (manager).", repair_part_add),
    ("part-use", "Fit parts to a job.", repair_part_use),
    ("part-uses", "Part fitting register (manager).", repair_part_uses),
    ("part-restock", "Restock a part (manager).", repair_part_restock),
    ("repairers-due", "Insurance lapsing soon (manager).", repair_repairers_due),
    ("position", "One session's queue and carbon (manager).", repair_position),
    ("summary", "Repair summary over a window (manager).", repair_summary_cmd),
)
