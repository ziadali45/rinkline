"""Manager commands, final part: the sensitive surface continued.

Split from ``permissions_manager_late`` so each file stays
reviewable; ``permissions_restricted`` merges every part into
the one manager map pinned against the registry. Every verb
is named explicitly, no wildcards.
"""

from __future__ import annotations

MANAGER_GROUPS_FINAL: dict[str, str] = {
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
    "netball": (
        "balls courts goals infringements matches player-position players "
        "position quarters recent-goals surfaces summary table team-position teams"
    ),
    "hockey": (
        "cards corners goals kinds matches pitches player-position players "
        "position recent-goals sticks summary surfaces table team-position teams"
    ),
    "lacrosse": (
        "faceoffs fields goals helmets kinds matches penalties player-position "
        "players position recent-goals summary surfaces table team-position teams"
    ),
    "handball": (
        "balls courts goals kinds matches player-position players position "
        "recent-goals sanctions summary surfaces table team-position teams "
        "throws timeouts"
    ),
}
