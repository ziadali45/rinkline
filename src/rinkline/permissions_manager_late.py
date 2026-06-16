"""Manager commands, second half: the sensitive surface.

Split from ``permissions_manager`` so each file stays
reviewable; ``permissions_restricted`` merges both halves
into the one manager map pinned against the registry. Every
verb is named explicitly, no wildcards.
"""

from __future__ import annotations

MANAGER_GROUPS_LATE: dict[str, str] = {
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
    "chess": (
        "games members-due night-add nights pay payments player-add players "
        "position puzzle-add puzzles standings summary"
    ),
    "pottery": (
        "firing-add firings glaze-add glaze-restock glazes kiln-add kilns "
        "kilns-due loads piece-add pieces position summary"
    ),
    "allotments": (
        "inspections let plantings plot-add plots position "
        "summary tenancies tenancies-due tenancy-end tenant-add tenants"
    ),
    "choir": (
        "balance eligibility performance-add performances piece-add pieces "
        "position programme-add rehearsal-add rehearsals singer-add singers summary"
    ),
    "fencing": (
        "bouts competition-add competitions entries enter fencer-add fencers "
        "licences-due piste-add pistes position standings summary"
    ),
    "astronomy": (
        "eyepiece-add eyepieces loan loans night-add nights observations "
        "observer-add observers position summary telescope-add "
        "telescopes telescopes-due"
    ),
    "seedlibrary": (
        "loans loans-due member-add members packet-add packet-restock packets "
        "position summary variety-add varieties viability"
    ),
    "modelrailway": (
        "entries entry-confirm exhibition-add exhibition-position exhibitions "
        "exhibitions-due fault-resolve faults faults-open layout-add "
        "layout-position layouts loco-add locos sessions summary"
    ),
    "photography": (
        "bookings camera-add cameras entries leaderboard lens-add lenses "
        "member-add member-position members outing-add outing-position "
        "outings outings-due prints summary"
    ),
    "bookclub": (
        "copies copy-add loans loans-due lost meeting-add meeting-position "
        "meetings member-add member-position members overdue ratings "
        "summary title-add title-position titles"
    ),
    "codingclub": (
        "cohort-add cohort-position cohorts learner-graduate "
        "learner-position learners mentor-add mentor-position mentors "
        "project-add projects reviews sessions sessions-due submissions summary"
    ),
    "textile": (
        "bookings bookings-due loom-add loom-position looms member-add members "
        "project-add project-position projects summary yarn yarn-add yarn-restock"
    ),
    "bowls": (
        "coaching ends match-position matches matches-due player-add "
        "player-position players rink-add rinks set-add sets summary "
        "team-add team-position teams"
    ),
    "darts": (
        "board-add boards fine-issue fines match-position matches matches-due "
        "player-add player-position players standings summary"
    ),
    "bridge": (
        "deals deck-add decks member-add members pair-add pair-position pairs "
        "session-complete sessions sessions-due standings summary table-add tables"
    ),
    "angling": (
        "matches matches-due member-add member-position members permit-revoke permits "
        "permits-expiring standings summary water-add water-position waters"
    ),
    "printmaking": (
        "bookings bookings-due edition-position editions ink ink-add member-add members paper "
        "paper-add plate-add plates press-add press-position presses summary"
    ),
    "orienteering": (
        "area-add areas control-add controls course-add course-position courses "
        "event-complete events events-due kit-add kits member-add member-position members "
        "results splits summary"
    ),
    "woodwork": (
        "bench-add bench-position benches bookings bookings-due member-add members "
        "project-add project-position projects summary timber timber-add tool-add tools"
    ),
    "glassblowing": (
        "batch-add batch-position batches bookings bookings-due frit frit-add furnace-add "
        "furnace-position furnaces member-add members piece-add piece-position pieces summary "
        "tool-add tools"
    ),
    "forge": (
        "bookings bookings-due coal coal-add hearth-add hearth-position hearths member-add "
        "members project-add project-position projects steel steel-add summary tool-add tools"
    ),
    "leather": (
        "bench-add bench-position benches bookings bookings-due hide-add hides member-add "
        "members project-add project-position projects summary thread thread-add tool-add tools"
    ),
    "orchard": (
        "bookings bookings-due graft-add grafts member-add members plot-add plot-position "
        "plots press-add presses summary tree-add tree-position trees"
    ),
    "sailing": (
        "boat-add boat-position boats bookings bookings-due entries entry-add member-add "
        "member-position members mooring-add moorings race-add races results sail-add sails "
        "summary"
    ),
    "sculptures": "block-add blocks pieces summary",
    "canoes": "hull-add hulls member-add summary",
    "minerals": "loans specimen-add specimens summary",
    "calligraphy": "accept commission-add commissions discard inks nib-add nibs summary",
    "detecting": "field-add fields find-return finds summary withdraw",
    "falconry": "bird-add bird-rest bird-retire birds flights summary",
    "mycology": "find-verify finds foray-add foray-cancel foray-complete forays summary",
    "snowshoe": (
        "bookings outings position route-add route-close route-reopen route-rest routes summary"
    ),
    "geocaching": "bugs finder hides logs position summary",
    "triathlon": "entries entry-position position races results summary",
    "icefishing": "board catches derbies entries hole-map position summary",
    "rowing": (
        "boat-add boat-retire boat-return boat-sideline boats crew fastest-ergs "
        "outing-position outings personal-best position summary"
    ),
    "badminton": (
        "bookings court-add court-retire court-return court-sideline courts "
        "match-position matches player-matches position rackets summary"
    ),
    "hamradio": (
        "antennas band-activity contacts entries position station-add station-reinstate "
        "station-retire station-suspend stations summary worked"
    ),
    "birdwatching": (
        "bookings life-list position sightings site-add site-close site-reopen "
        "site-rest sites species summary walk-position walks"
    ),
    "discgolf": (
        "course-add course-close course-reopen course-rest courses discs holes "
        "player-rounds position round-position rounds summary"
    ),
    "scrabble": "games players plays position sets summary",
    "croquet": "lawns matches player-position players position summary turns",
    "tabletennis": "bats games matches player-position players position summary tables",
    "squash": "appeals courts games matches player-position players position rackets summary",
    "volleyball": "courts matches players position sets substitutions summary team-position teams",
    "weightlifting": (
        "attempts bars entries lifter-position lifters meets platforms position summary"
    ),
    "swimming": "entries galas pools position results summary swimmer-position swimmers",
    "judo": "contests judoka judoka-position mats position scores summary",
    "gymnastics": (
        "apparatus apparatus-position entries entry-position gymnast-position gymnasts "
        "medal-table "
        "meets position routines summary team-position teams"
    ),
    "boxing": (
        "bouts boxer-position boxers class-position gloves medical-position medicals "
        "position ring-position "
        "rings rounds summary"
    ),
    "athletics": (
        "athlete-position athletes entries event-position meets position "
        "qualifying-position results "
        "starts summary track-position tracks"
    ),
    "karate": (
        "bouts dojo-position dojos grade-position gradings karateka karateka-position "
        "technique-position "
        "kata position scores summary"
    ),
    "bowling": (
        "bowler-position bowlers frames games lane-position lanes league-position "
        "leagues position "
        "series-position shoes summary"
    ),
    "snooker": ("breaks cues frames matches player-position players position summary tables"),
    "golf": ("carts courses holes player-position players position rounds scores summary"),
    "cricket": ("balls kit matches pitches player-position players position summary teams"),
    "pickleball": ("courts games matches paddles player-position players position rallies summary"),
    "go": (
        "board-position boards ladder matches moves player-position players "
        "position recent-results results sizes stone-sets summary winners"
    ),
    "backgammon": (
        "board-position boards dice-sets games leaderboard matches player-position recent-games "
        "cubes players position rolls summary targets"
    ),
    "rugby": (
        "balls cards matches pitches player-position players position recent-scores scores summary "
        "kinds surfaces table team-position teams"
    ),
    "baseball": (
        "bats diamonds games halves pitching player-position players "
        "position recent-games runs standings summary surfaces team-position teams"
    ),
}
