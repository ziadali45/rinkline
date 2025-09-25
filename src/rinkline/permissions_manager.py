"""Manager commands: the sensitive surface.

Split from ``permissions_restricted`` so the manager register —
names, money out, safety and pricing state — reads separately
from the small admin group. Grouped by noun with every verb
named explicitly, no wildcards, and expanded by ``permissions``
into the flat map pinned in both directions against the registry.
"""

from __future__ import annotations

MANAGER_GROUPS: dict[str, str] = {
    "actors": "list",
    "addons": "list summary total",
    "aed": "consumables cylinder-add return summary unit-add",
    "air": "clear",
    "ammonia": "clear",
    "boards": "book renew summary",
    "broadcast": "deal-add deals position-add position-status revenue summary",
    "camps": "add enrolments summary",
    "catering": "cancel list show summary",
    "certifications": (
        "education-list education-reject education-summary education-verify "
        "expire expiring list record reinstate revoke show suspend verify audit "
        "checks document-add document-reject documents"
    ),
    "cleaning": (
        "consumable-add consumables deep-clean-add deep-clean-cancel deep-cleans "
        "stock-restock summary zone-add zone-retire"
    ),
    "coaches": "add availability-add list",
    "concessions": "add order-cancel summary supplier-add suppliers write-off",
    "contractors": "add expiring list on-site permits revoke status summary",
    "dropin": "add summary",
    "equipment": (
        "add inspection-clear inspection-summary retire summary disposals dispose "
        "warranties warranty-add"
    ),
    "fire": "add clear retire summary",
    "firstaid": "logs show summary supply-add supply-retire",
    "fittings": "summary",
    "fleet": "fills service status summary vehicle-add",
    "foodsafety": "breaches point-add release summary",
    "games": "cancel reschedule schedule",
    "gear": "add retire summary",
    "giftcards": "expire expiring freeze liability unfreeze void",
    "groups": "cancel list show summary",
    "guests": "expire void",
    "ice-quality": "summary surface-summary",
    "incidents": (
        "escalate action-cancel action-verify actions actions-overdue summary "
        "witness-verify witness-withdraw witnesses"
    ),
    "keys": "deactivate expiring holders issue list show summary",
    "leagues": "add award-add award-revoke",
    "lessons": (
        "add cancel milestone-verify badge-award badge-revoke progression-summary skill-assessments"
    ),
    "lighting": "defects fitting-add replacement-plan retire summary",
    "lockers": (
        "add retire return-to-service transfers waitlist waitlist-expire audit-add "
        "audit-clear audits key-replace key-waive keys summary"
    ),
    "lost": (
        "ageing attempts dispose bin-add bin-audit bin-retire donation-collect donations summary"
    ),
    "maintenance": (
        "cancel overdue part-add parts preventive preventive-add preventive-pause "
        "preventive-resume summary"
    ),
    "memberships": (
        "cancel expiring reminder-expire reminder-summary reminders reminders-due "
        "renew renewals usage void-visit card-issue card-replace cards summary transfer transfers"
    ),
    "officials": "add assignments expiring fees list pay show status summary",
    "panels": "panel-add replacement-plan return summary",
    "parking": "permit-cancel permits summary",
    "parties": (
        "amend-guests balance cancel feedback-followup feedback-followups "
        "feedback-position guests-list host-swap host-swaps list payments show "
        "feedback feedback-review hosts summary"
    ),
    "payroll": "add-line create finalise lines list pay quote show summary void-line",
    "proshop": "add price refund retire sales summary",
    "refrigeration": "cost efficiency forecast resolve-alert",
    "rentals": "add-pair retire damage-settle damage-waive damages service-history summary",
    "resurfacing": (
        "assign cancel summary sweep-missed blade-passes endorse endorsement-check "
        "endorsement-reinstate endorsement-suspend endorsements"
    ),
    "roof": "leaks make-safe repair summary zone-add",
    "rooms": "add allocate allocations status summary",
    "scoreboard": "display-add restore summary",
    "seating": "ageing faults repair section-add section-status summary write-off",
    "security": "approve cameras disclose purge-due refuse request requests show summary",
    "sessions": "add cancel refund staffing staffing-list summary",
    "sharpening": (
        "cancel measurements pass-expire pass-refund pass-summary quality-summary revenue reworks"
    ),
    "sheets": "add close reopen thickness-summary",
    "shifts": "cancel swap",
    "staff": (
        "add deactivate hours list show timeoff-approve timeoff-balance timeoff-deny "
        "timeoff-list appraisal-add appraisal-dispute appraisals reviews-due summary "
        "warning-add warning-overturn warnings"
    ),
    "system": "metrics",
    "teams": "add withdraw",
    "tickets": "list show summary",
    "tournaments": "create",
    "utilities": "meter-add readings retire summary void",
    "volunteers": "add assignments expiring hours list show status summary",
    "waste": "collections stream-add stream-status summary void",
    "water": "outlet-add release retire summary",
    "cash": "bank counts deposit deposits position reconcile summary till-add tills",
    "corporate": "account-add accounts ageing invoice invoices position summary void",
    "dehumidifiers": "summary unit-add unit-status",
    "ice-contracts": "activate add balance bookings cancel-booking list show summary",
    "jerseys": "add issues laundry-return laundry-send overdue summary",
    "loyalty": "balance expire list summary",
    "permits": "add lapsed list renew summary surrender",
    "referrals": "codes expire list qualify redeem reject summary",
    "season-passes": "expire freeze list product-add scans summary unfreeze",
    "vending": "clear-fault machine-add refill slot-add summary",
    "accessibility": "adjustment-fulfil adjustments audit checks-due close defects overdue summary",
    "asbestos": "add due encapsulate inspect materials remove summary",
    "battery": "dispatch summary unit-add",
    "brine": "circuit-add leak-close summary",
    "chemicals": "add close-spill reviews-due stock summary",
    "ev": "charger-add clear-fault refund summary",
    "gritting": "barn-add barns calibrations deliver summary",
    "ice-paint": "job-add stock stock-add summary",
    "lifts": "add defect drill drills drills-overdue examine remedy summary",
    "music": "expiring licence-add reinstate summary track-report tracks",
    "noise": "close mitigation-add mitigation-complete mitigations overdue source-add summary",
    "pat": "appliance-add appliances repair-add repair-complete repairs retire summary",
    "pests": "close-proofing readings station-add stations summary treat",
    "safeguarding": "act check-bar overdue refer report summary",
    "signage": "add order-add order-receive orders restore summary",
    "solar": "cleaning-due cleanings inspect restore string-add summary",
    "turnstiles": "closure-add closure-cancel closures lane-add reconcile reset summary",
    "carbon": "entries factor-add factor-retire offset-add offsets summary",
    "weather": (
        "alert-add alert-close calibrate calibration-due forecast-accuracy "
        "forecast-add sensor-add summary"
    ),
    "curling": "nips pebble-runs set stone-add stone-repair stones summary",
    "concussion": "assess assessments clear clearances position show stage stages summary",
    "billets": (
        "end families family family-add family-approve pay payments place placements summary"
    ),
    "bursaries": "applications apply award awards pay payments position refuse summary",
    "tryouts": (
        "evaluate evaluations expire offer offers ranking respond session-add session-close summary"
    ),
    "dryland": "block-add blocks progress summary test-record tests",
    "schools": (
        "book cancel complete feedback feedback-add position summary transport "
        "transport-book visits"
    ),
    "complaints": (
        "ack investigate investigations list overdue record resolutions resolve show summary"
    ),
    "uniforms": "issue issues position return returns stock stock-add summary",
    "blades": "add fit fittings list overdue position remove retire sharpen sharpenings summary",
    "snowpit": "clear clearings drain-checks loads summary",
    "netting": "inspections repairs section-add summary",
    "trophies": "add custody lend list return summary winner-add winners",
    "archives": "item-add items lend loans position readings return scan scans summary",
    "mailing": (
        "campaign campaigns list-add list-pause lists position subscribe subscribers "
        "summary unsubscribe"
    ),
    "rigging": "inspect inspections loads point-add summary",
    "conversion": (
        "checks complete cover list plan position refreeze-begin refreezes summary uncover"
    ),
    "bootdrying": "cycles disinfections rack-add summary",
    "sleds": "add fit fittings inspect inspections list position return summary",
    "costumes": "add alter alterations clean cleanings hire hires list return summary",
    "players": "check suspend suspension-overturn suspension-serve suspensions",
    "speedskating": "best laps pairs races result summary transponder-add transponders",
    "icedance": "end pairings partner-add partners position summary tests unpaired",
    "powerskating": ("assessments cancel clinic-add clinics complete enrolments position summary"),
    "floodwater": "batches discard stock summary tests unit-add unit-retire units",
    "subfloor": "isolate loop-add loops position readings reinstate retire risks summary",
    "lux": "measurements position rig-add rig-retire rigs scene-add scenes summary usages",
    "mascot": ("appearances book cancel clean cleanings mascot-add mascots position rest summary"),
    "insurance": (
        "assess claims lapse policies policy-add position reject report settlements settle summary"
    ),
    # Matchday registers: owner, player, patient, and seller names,
    # registration numbers, and money out stay manager-only.
    "cyclestore": (
        "dispose-abandoned permit permit-renew permits rack-add remove-abandoned summary"
    ),
    "gameclock": "clock-add clock-retire summary",
    "iceads": "install remove summary",
    "penalty-box": "box-add box-close box-reopen seated servings summary",
    "physio": (
        "book bookings cancel complete equipment-add no-show practitioner-add practitioners summary"
    ),
    "ringette": "game-add games result ring-add rings summary team-add",
    "skateaids": "aid-add aid-retire damage repair-complete summary",
    "exchange": "expire list listings sell summary withdraw",
    "synchro": "performance summary team-add",
    "replay": "camera-add decide due-deletion export export-delete exports summary",
    "pucks": "buy summary",
    "goalframes": "frame-add frame-retire net-replace nets-due summary",
    # Sample codes and chain of custody: manager-only past the
    # catalogue, with no athlete names stored anywhere to leak.
    "antidoping": (
        "handover kit-add kit-issue kit-void kits samples seal session-close "
        "session-open station-check summary"
    ),
    "pressbox": (
        "accredit accreditations bib-add bib-charge bibs collect game-add games no-shows summary"
    ),
    # Kit room, plant, clubhouse, and governance registers: borrower,
    # hirer, member, customer, casualty, player, and money records
    # stay manager-only past the viewer catalogue.
    "goaliekit": "add summary",
    "sticks": "buy settle summary",
    "helmets": "add summary",
    "edger": "add blade-change summary",
    "heatrecovery": "commission summary",
    "softener": "commission salt-deliver summary",
    "ahu": "commission filter-change summary",
    "lightning": "add repair summary",
    "terminals": "list register settle summary",
    "towels": "buy summary",
    "recovery": "add screen summary",
    "bootoven": "add summary",
    "benches": "add grease-overdue repair summary",
    "stretchers": "add deploy summary",
    "scouting": "add consent expense players report summary viewing",
    "appeals": "convene decide list lodge summary withdraw",
    # Player names, driver names, contractor costs, and every
    # summary's money stay manager-only past the catalogue.
    "mouthguards": "dispatch order orders pay summary",
    "coolingtower": "clean commission dose summary",
    "compressoroil": "change deliver register summary",
    "travel": "book expense summary",
    "mixingvalves": "register retire service summary",
    "neckguards": "issues lost order register retire summary",
    "shielding": "order register summary",
    "generator": "fuel register retire service summary",
    "wristbands": "buy discontinue open summary",
    "stewards": "attendance briefing cover deploy plan register register-list summary suspend",
    "chargebacks": "decide disputes evidence open position summary",
    "radios": "issues license lost register summary",
    "lonework": "acknowledge close escalate overdue plan shifts summary",
    "hydration": "filter-change register retire summary",
    "auction": "bids cancel-lot close-lot create-lot relist-lot settle summary",
    "pricing": "add-rule locks retire-rule summary",
    "wifi": "extend position revoke summary vouchers",
    "rainwater": "filter-change register retire summary",
    "photos": "complete-day consent orders schedule-day summary",
    "assets": "dispose impair position register register-list summary value write-off",
    "leases": "add-item list position summary",
    # Sponsor, production, custody, and contractor money stays manager.
    "skateathon": (
        "cancel collect complete create finish-skater open pledges position summary waive"
    ),
    "filmhire": (
        "book cancel create damage damage-add damage-settle damage-waive pay position "
        "quote start summary wrap"
    ),
    "polling": (
        "box-add box-move box-to-count boxes check checks clear close create "
        "deliver-booths open summary"
    ),
    "resale": "disputes pay-seller position refund-event release-payout resolve-dispute summary",
    "snow": (
        "cancel close complete-visit contracts create pay position salt-topup summary visit visits"
    ),
    "seeding": "complete create disputes draw lock resolve-dispute summary",
    "kitlaundry": (
        "claim-add claim-settle claims contract-add contract-pause contracts loads "
        "history overdue position summary"
    ),
    "grants": (
        "application-add applications award claim close evidence lodge "
        "funder milestone-add milestones position stale summary"
    ),
    "greasetraps": (
        "location overdue position readings sample service services summary trap-add "
        "trap-retire traps trend"
    ),
    "pasystem": (
        "announcements emergencies faults kind-position position summary test zone-add "
        "zone-retire zones"
    ),
    "tours": (
        "book booking-cancel bookings confirm guide-hours guide-schedule position "
        "route-position summary tour-add tour-cancel tours"
    ),
    "activation": (
        "assess category deliverable-add deliverables expiring position seats "
        "sponsorship-add sponsorship-end sponsorships summary"
    ),
    "coachcontracts": (
        "contract-add contracts end expiring kind-position notice position review "
        "reviews session-week summary"
    ),
    "creche": (
        "book booking-cancel bookings child-add children incident-close incidents "
        "overdue position room-add rooms summary"
    ),
    "blooddrive": (
        "appointments book cost-add defer drive-add drive-close drives "
        "group-position position summary"
    ),
    "sensory": (
        "book booking-cancel bookings cleaning-due equipment equipment-add "
        "position room-add rooms summary"
    ),
    "esports": (
        "book booking-cancel bookings enter entries position result "
        "station-add station-position stations summary tournament-add "
        "tournament-start tournaments"
    ),
    "kitrepairs": "collect job-add jobs overdue position summary warranty-add",
    "cryo": (
        "book chamber-add chambers expiring nitrogen-add position session-cancel sessions summary"
    ),
    "lasershow": (
        "book calibration-due confirm effect-add position projector-add "
        "projectors show-add show-cancel shows summary ticket-cancel tickets"
    ),
    "broomball": (
        "equipment equipment-add fixture-add fixture-cancel fixtures loan "
        "loans lost overdue player-add players position summary team-add teams"
    ),
    "jumbotron": (
        "board-add boards calibration-due faults position show-add "
        "show-cancel shows spot spot-cancel spots summary"
    ),
    "cloakroom": "dispose history position summary sweep tickets",
    "apiary": (
        "due harvest harvests hive-add hives inspections position sale "
        "sales summary treat treatments"
    ),
    "radon": (
        "action detector-add detectors placements position readings "
        "remediate remediations retest-due summary"
    ),
    "vaccination": (
        "appointments batch-add batches book dose expiring position "
        "session-add session-close sessions summary wastage"
    ),
    "fireworks": (
        "book confirm display-add display-cancel displays misfire "
        "position shell-add shells summary tickets"
    ),
    "climbing": (
        "ascents book booking-cancel bookings falls harness-add harness-hire "
        "harnesses hires position route-add route-strip routes routes-due "
        "summary wall-add walls"
    ),
    "sauna": (
        "book booking-cancel bookings cabin-add cabins cleanings fault-resolve "
        "faults faults-overdue incidents position readings summary"
    ),
    "archery": (
        "book booking-cancel bookings bow-add bows bows-due ends inspections "
        "leaderboard position range-add ranges session-add sessions summary"
    ),
    "toollibrary": (
        "borrow loans maintenance-list member-add members overdue pay payments "
        "position renew reservations reserve summary tool-add tools"
    ),
    "hearing": (
        "appointments audiometer-add audiometers book booking-cancel booth-add "
        "booths calibrations calibrations-due complete position referral-send "
        "referrals summary thresholds"
    ),
    "farmersmarket": (
        "book day-add days inspections pitch-cancel pitches position sales "
        "sales-record summary trader-add traders traders-due waste"
    ),
    "repaircafe": (
        "item-add items jobs part-add part-restock part-uses parts position "
        "repairer-add repairers repairers-due session-add sessions summary"
    ),
}
