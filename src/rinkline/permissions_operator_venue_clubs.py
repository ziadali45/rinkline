"""Operator commands, second half: the desk surface continued.

Split from ``permissions_operator`` so each file stays
reviewable; ``permissions`` merges both halves into the one
operator map pinned against the registry. Every verb is
named explicitly, no wildcards.
"""

from __future__ import annotations

OPERATOR_GROUPS_LATE: dict[str, str] = {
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
    "gymnastics": (
        "apparatus-add apparatus-retire apparatus-return apparatus-sideline entry-add "
        "entry-withdraw gymnast-add gymnast-reinstate gymnast-retire gymnast-suspend "
        "meet-finish meet-schedule meet-start routine team-add team-reinstate "
        "team-retire team-suspend"
    ),
    "boxing": (
        "bout-cancel bout-schedule bout-start bout-stop boxer-add boxer-reinstate "
        "boxer-retire boxer-suspend gloves-add gloves-retire gloves-return "
        "gloves-sideline medical ring-add ring-retire ring-return ring-sideline round"
    ),
    "athletics": (
        "athlete-add athlete-reinstate athlete-retire athlete-suspend entry-add "
        "entry-withdraw meet-finish meet-schedule meet-start result start track-add "
        "track-retire track-return track-sideline"
    ),
    "karate": (
        "bout-cancel bout-finish bout-schedule bout-start dojo-add dojo-retire "
        "dojo-return dojo-sideline grading karateka-add karateka-reinstate karateka-retire "
        "karateka-suspend kata-record score"
    ),
    "bowling": (
        "bowler-add bowler-reinstate bowler-retire bowler-suspend frame game-cancel "
        "game-schedule game-start lane-add lane-retire lane-return lane-sideline "
        "league-add league-reinstate league-retire league-suspend shoes-add "
        "shoes-retire shoes-return shoes-sideline"
    ),
    "snooker": (
        "break cue-add cue-retire cue-return cue-sideline frame "
        "match-cancel match-schedule match-start player-add "
        "player-reinstate player-retire player-suspend table-add "
        "table-retire table-return table-sideline"
    ),
    "golf": (
        "cart-add cart-retire cart-return cart-sideline course-add "
        "course-retire course-return course-sideline hole-add "
        "player-add player-reinstate player-retire player-suspend "
        "round-cancel round-schedule round-start score"
    ),
    "cricket": (
        "ball kit-add kit-retire kit-return kit-sideline match-cancel "
        "match-schedule match-start pitch-add pitch-retire pitch-return "
        "pitch-sideline player-add player-reinstate player-retire "
        "player-suspend team-add team-reinstate team-retire "
        "team-suspend"
    ),
    "pickleball": (
        "court-add court-retire court-return court-sideline game "
        "match-cancel match-schedule match-start paddle-add "
        "paddle-retire paddle-return paddle-sideline player-add "
        "player-reinstate player-retire player-suspend rally"
    ),
    "go": (
        "board-add board-retire board-return board-sideline match-cancel "
        "match-schedule match-start move move-void player-add player-reinstate "
        "player-retire player-suspend result stones-add stones-retire "
        "stones-return stones-sideline"
    ),
    "backgammon": (
        "board-add board-retire board-return board-sideline cube dice-add "
        "dice-retire dice-return dice-sideline game match-cancel "
        "match-schedule match-start player-add player-reinstate "
        "player-retire player-suspend roll roll-void"
    ),
    "rugby": (
        "ball-add ball-retire ball-return ball-sideline card match-cancel "
        "match-finish match-schedule match-start pitch-add pitch-retire "
        "pitch-return pitch-sideline player-add player-reinstate "
        "player-retire player-suspend score score-void team-add team-reinstate "
        "team-retire team-suspend"
    ),
    "baseball": (
        "at-bat bat-add bat-retire bat-return bat-sideline diamond-add "
        "diamond-retire diamond-return diamond-sideline game-cancel "
        "game-schedule game-start half half-void pitching-record player-add "
        "player-reinstate "
        "player-retire player-suspend team-add team-reinstate team-retire "
        "team-suspend"
    ),
    "netball": (
        "ball-add ball-retire ball-return ball-sideline court-add court-retire "
        "court-return court-sideline goal goal-void infringement match-cancel "
        "match-finish match-schedule match-start player-add player-reinstate "
        "player-retire player-suspend team-add team-reinstate team-retire "
        "team-suspend"
    ),
    "hockey": (
        "card corner goal goal-void match-cancel match-finish match-schedule "
        "match-start pitch-add pitch-retire pitch-return pitch-sideline "
        "player-add player-reinstate player-retire player-suspend stick-add "
        "stick-retire stick-return stick-sideline team-add team-reinstate "
        "team-retire team-suspend"
    ),
    "lacrosse": (
        "faceoff field-add field-retire field-return field-sideline goal "
        "goal-void helmet-add helmet-retire helmet-return helmet-sideline "
        "match-cancel match-finish match-schedule match-start penalty "
        "player-add player-reinstate player-retire player-suspend team-add "
        "team-reinstate team-retire team-suspend"
    ),
    "handball": (
        "ball-add ball-retire ball-return ball-sideline court-add court-retire "
        "court-return court-sideline goal goal-void match-cancel match-finish "
        "match-schedule match-start player-add player-reinstate player-retire "
        "player-suspend sanction team-add team-reinstate team-retire "
        "team-suspend throw timeout"
    ),
}
