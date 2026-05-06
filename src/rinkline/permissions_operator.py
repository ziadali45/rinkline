"""Operator commands: the desk surface.

Split from ``permissions_public`` so the operator register —
bookings, payments in, safety records, no registers of names
and no money out — reads separately from the viewer surface.
Grouped by noun, one explicit verb list per noun, no
wildcards; ``permissions`` expands these groups into the flat
map pinned against the registry.
"""

from __future__ import annotations

OPERATOR_GROUPS: dict[str, str] = {
    "addons": "cancel fulfil order",
    "aed": "check deploy restock",
    "air": "record",
    "ammonia": "act record",
    "boards": "cancel pay",
    "broadcast": "cancel finish go-live schedule",
    "camps": "cancel complete enrol pay",
    "catering": "amend book due fulfil pay",
    "certifications": "coach-status education-compliance education-record check-record",
    "cleaning": "audit correct deep-clean-complete stock-use",
    "coaches": "availability-list",
    "concessions": "low-stock order orders receive refund restock sales sell",
    "contractors": "close permit",
    "dropin": "cancel check-in complete pay players register teams",
    "equipment": (
        "checkout inspect inspections inspections-due list overdue-returns return "
        "service service-due service-history show warranty-claim"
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
    "ice-quality": "check list hardness-record temp-record",
    "incidents": "report resolve triage action-add action-complete witness-add",
    "keys": "expire lost renew returned",
    "lessons": (
        "assess enrol milestone-record progress waitlist-accept waitlist-join "
        "waitlist-list waitlist-promote withdraw skill-assess"
    ),
    "lighting": "test",
    "lockers": (
        "assign inspect inspections list maintenance overdue release renew "
        "transfer waitlist-accept waitlist-cancel waitlist-join waitlist-offer "
        "waitlist-position key-issue"
    ),
    "lost": "claim list report search sweep transfer transfers donation-add",
    "maintenance": "add assign complete start part-fit part-return preventive-complete",
    "memberships": (
        "add check check-in freeze list reminder-convert reminder-send show visits card-lost"
    ),
    "officials": "assign complete decline",
    "panels": "impact inspect",
    "parking": "enter exit permit permit-pay stays",
    "parties": (
        "book complete confirm feedback-add guests-add guests-rsvp host-add "
        "host-confirm pay staffing"
    ),
    "players": "injure list register release return",
    "proshop": "low-stock restock sell warranty",
    "refrigeration": "ack-list acknowledge record",
    "rentals": "rent return damage-report service-log",
    "resurfacing": "complete overdue plan start blade-fit",
    "roof": "inspect leak",
    "rooms": "cancel check-in check-out no-show",
    "scoreboard": "aired cancel fault schedule",
    "seating": "fault",
    "security": "camera-add fault restore",
    "sessions": (
        "admit staffing-add staffing-confirm waitlist-accept waitlist-join waitlist-promote"
    ),
    "sharpening": (
        "collect list order overdue pass-buy pass-list pass-redeem pass-show queue "
        "ready show start measure rework-complete rework-report"
    ),
    "sheets": "resurface edge-log edge-work survey-add",
    "shifts": "add clock-in clock-out list no-show",
    "staff": "timeoff-cancel timeoff-request appraisal-acknowledge",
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
    "accessibility": "adjustment-add check",
    "battery": "cycle deliver move",
    "brine": "record topup",
    "chemicals": "dilute issue spill",
    "ev": "end fault pay start",
    "gritting": "calibrate run",
    "ice-paint": "layer marking return",
    "lifts": "entrapment",
    "music": "log track-log volume",
    "noise": "complain record",
    "pat": "test",
    "pests": "proofing station-reading visit",
    "signage": "inspect",
    "solar": "clean fault record",
    "turnstiles": "alarm record",
    "weather": "alert-ack record",
    "carbon": "record",
    "curling": "nip pebble",
    "dryland": "book complete",
    "snowpit": "drain-check dump",
    "netting": "inspect repair",
    "archives": "reading",
    "rigging": "hang strike",
    "conversion": "check refreeze",
    "bootdrying": "cycle cycle-complete disinfect",
    "speedskating": "battery lap race-add",
    "icedance": "pair test",
    "powerskating": "assess enrol withdraw",
    "floodwater": "produce test use",
    "subfloor": "reading",
    "lux": "measure usage",
    "mascot": "complete",
    "cyclestore": "notice-abandoned repair-report",
    "gameclock": "horn-test period sync",
    "iceads": "inspect seal",
    "penalty-box": "clock-check release serve",
    "physio": "equipment-due equipment-service room-check",
    "ringette": "clock-check violation",
    "skateaids": "allocate clean return",
    "exchange": "check",
    "synchro": "deduction element",
    "replay": "camera-check challenge",
    "pucks": "cull freezer-check issue return",
    "goalframes": "displacement inspect",
    "pressbox": "bib-issue bib-return",
    "goaliekit": "damage loan release return",
    "sticks": "break issue return",
    "helmets": "hire lost return wash",
    "edger": "charge run survey",
    "heatrecovery": "loop-status pasteurise reading",
    "softener": "reading regenerate",
    "ahu": "reading unit-status",
    "lightning": "earth-test inspect strike",
    "terminals": "inspect offline-sale upload",
    "towels": "issue return wash",
    "recovery": "book complete water-test",
    "bootoven": "bake fit punch",
    "benches": "allocate gate-check grease",
    "stretchers": "decontaminate drill inspect",
    "mouthguards": "collect fitting impression",
    "coolingtower": "reading tower-status",
    "compressoroil": "sample top-up",
    "travel": "finish leg plan",
    "mixingvalves": "isolate test",
    "neckguards": "inspect issue receive return",
    "shielding": "clean fit inspect",
    "generator": "load-test",
    "wristbands": "issue spoil",
    "radios": "issue return swap-battery",
    "lonework": "checkin start",
    "hydration": "flush reading",
    "auction": "place-bid",
    "pricing": "expire-locks lock quote redeem",
    "wifi": "end-session issue report-abuse start-session",
    "rainwater": "draw rainfall",
    "photos": "book-slot deliver mark-done mark-shot order pay position retake",
    "leases": "create pay return",
    "skateathon": "pledge register start-skater withdraw-skater",
    "filmhire": "power-log",
    "polling": "tally",
    "resale": "buy dispute list withdraw",
    "seeding": "dispute enter meeting withdraw",
    "kitlaundry": "collect cycle load-dry load-ready load-receive",
    "grants": "spend",
    "greasetraps": "reading",
    "pasystem": "cancel fault play repair schedule",
    "tours": "briefing check-in complete",
    "activation": "delivery",
    "creche": "check-in incident-add pickup ratio-check",
    "blooddrive": "arrive donate drive-open",
    "sensory": "check-in clean complete reading",
    "esports": "check-in complete",
    "kitrepairs": "job-ready job-start labour part-fit pay",
    "cryo": "complete oxygen-check screen",
    "lasershow": "check-in safety-check show-complete",
    "broomball": "result return",
    "jumbotron": "fault fault-repair reading show-play",
    "cloakroom": "audit collect store",
    "apiary": "inspect",
    "radon": "place read",
    "vaccination": "arrive fridge-check session-open",
    "fireworks": "check-in fire weather-check",
    "climbing": "ascent-record belay-check check-in fall-record harness-return route-close",
    "sauna": "check-in cleaning fault-report incident-record reading",
    "archery": "check-in end-record inspection session-complete session-open",
    "toollibrary": "maintenance tool-return",
    "hearing": "calibration check-in threshold-record",
    "farmersmarket": "check-in inspection waste-record",
    "repaircafe": "item-collect job-finish job-start part-use",
    "chess": "game-record puzzle-attempt",
    "pottery": "firing-complete firing-cool firing-start glaze-use load piece-collect",
    "allotments": "harvest inspect sow water-read",
    "choir": "attendance-mark copy-issue copy-return rehearsal-held",
    "fencing": "bout-record competition-start entry-check-in kit-check",
    "astronomy": "loan-return night-held observation-record",
    "seedlibrary": "borrow germination-test return",
    "modelrailway": "enter entry-withdraw fault-repair fault-report session-record",
    "photography": (
        "book booking-cancel booking-checkin camera-loan camera-return "
        "entry-judge entry-submit print-collect print-order"
    ),
    "bookclub": "borrow copy-reserve meeting-attend meeting-hold rate return",
    "codingclub": "enrol learner-activate resubmit review session-add session-hold submit",
    "textile": (
        "book booking-cancel booking-checkin booking-complete dye inspect project-advance yarn-use"
    ),
    "bowls": (
        "coaching-book coaching-hold end-record match-abandon match-finish "
        "match-start schedule set-loan set-return"
    ),
    "darts": (
        "fine-settle inspect leg-abandon match-cancel match-schedule match-start practice visit"
    ),
    "bridge": (
        "deck-inspect enter entry-checkin entry-withdraw result session-cancel "
        "session-schedule session-start"
    ),
    "angling": (
        "catch enter entry-checkin entry-withdraw inspect match-cancel match-complete "
        "match-schedule match-start permit-issue permits-expire stock"
    ),
    "printmaking": (
        "book booking-cancel booking-checkin booking-complete edition-close edition-open "
        "impression ink-restock inspect paper-restock"
    ),
    "orienteering": (
        "enter entry-start entry-withdraw event-cancel event-schedule event-start finish "
        "kit-inspect punch"
    ),
    "woodwork": (
        "book booking-cancel booking-checkin booking-complete finish moisture project-advance "
        "sharpen timber-restock timber-use"
    ),
    "glassblowing": (
        "anneal batch-restock book booking-cancel booking-checkin booking-complete frit-use gather "
        "inspect piece-advance"
    ),
    "forge": (
        "book booking-cancel booking-checkin booking-complete coal-burn dress project-advance "
        "quench steel-restock steel-use"
    ),
    "leather": (
        "book booking-cancel booking-checkin booking-complete cut dye hide-restock thread-use "
        "project-advance stitch strop"
    ),
    "orchard": (
        "book booking-cancel booking-checkin booking-complete graft-outcome harvest inspect "
        "pressing prune spray tree-advance"
    ),
    "sailing": (
        "book booking-cancel booking-checkout booking-return entry-finish entry-retire "
        "inspect mooring-assign mooring-release outing race-sail repair"
    ),
    "sculptures": "finish melt-check retire start",
    "canoes": "book buoyancy-check launch return",
    "minerals": "loan lost return test",
    "calligraphy": "deliver log-strokes mix",
    "detecting": "find sweep",
    "falconry": "flight weigh",
    "mycology": "book find",
    "snowshoe": (
        "book booking-cancel booking-checkin booking-noshow conditions "
        "outing-cancel outing-complete outing-plan"
    ),
    "geocaching": "archive bug-drop bug-lost bug-pickup bug-release disable hide log maintain",
    "triathlon": (
        "dnf dns enter finish penalty penalty-overturn penalty-serve race-add "
        "race-cancel race-close race-complete race-open split withdraw"
    ),
    "icefishing": (
        "assign checkin derby-add derby-cancel derby-close derby-open enter "
        "hole-close hole-drill reject verify weigh withdraw"
    ),
    "rowing": "cancel complete erg erg-void launch outing-plan seat-assign seat-withdraw",
    "badminton": (
        "book cancel checkin game game-void match-start noshow racket-add "
        "racket-return racket-sideline restring shuttles walkover"
    ),
    "hamradio": (
        "antenna-add antenna-retire antenna-return contact contact-void "
        "contest-enter contest-settle contest-withdraw qsl-confirm qsl-send swr"
    ),
    "birdwatching": (
        "book cancel checkin noshow reject sighting verify walk-cancel walk-complete walk-plan"
    ),
    "discgolf": (
        "disc-add disc-found disc-lost disc-retire hole-add hole-return "
        "hole-sideline round-abandon round-complete round-start score score-void"
    ),
    "scrabble": (
        "challenge game-cancel game-finish game-schedule game-start play "
        "player-add player-reinstate player-retire player-suspend set-add "
        "set-retire set-return set-sideline"
    ),
    "croquet": (
        "bisque lawn-add lawn-retire lawn-return lawn-sideline match-cancel "
        "match-finish match-schedule match-start player-add player-reinstate "
        "player-retire player-suspend turn"
    ),
    "tabletennis": (
        "bat-add bat-found bat-lost bat-retire game match-cancel match-schedule "
        "match-start player-add player-reinstate player-retire player-suspend "
        "table-add table-retire table-return table-sideline"
    ),
    "squash": (
        "appeal court-add court-retire court-return court-sideline game match-cancel "
        "match-schedule match-start player-add player-reinstate player-retire "
        "player-suspend racket-add racket-found racket-lost racket-retire"
    ),
    "volleyball": (
        "court-add court-retire court-return court-sideline match-cancel match-schedule "
        "match-start player-add player-reinstate player-retire player-suspend set "
        "substitution team-add team-reinstate team-retire team-suspend"
    ),
    "weightlifting": (
        "attempt bar-add bar-retire bar-return bar-sideline entry-add entry-withdraw "
        "lifter-add lifter-reinstate lifter-retire lifter-suspend meet-finish "
        "meet-schedule meet-start platform-add platform-retire platform-return "
        "platform-sideline"
    ),
    "swimming": (
        "entry-add entry-withdraw gala-finish gala-schedule gala-start pool-add "
        "pool-retire pool-return pool-sideline result seed swimmer-add "
        "swimmer-reinstate swimmer-retire swimmer-suspend"
    ),
    "judo": (
        "contest-cancel contest-finish contest-schedule contest-start judoka-add "
        "judoka-reinstate judoka-retire judoka-suspend mat-add mat-retire mat-return "
        "mat-sideline score"
    ),
}
