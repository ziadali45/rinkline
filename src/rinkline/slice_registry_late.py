"""The slice catalogue, second half: later slices in order.

Split from ``slice_registry`` so each file stays reviewable;
``slice_registry`` concatenates both halves into the one
ordered catalogue the registry loads.
"""

from __future__ import annotations

SLICE_NAMES_LATE = (
    # Depth: guards, tower, oil, travel, and blended water.
    "mouthguards",
    "cooling_tower",
    "compressor_oil",
    "team_travel",
    "mixing_valves",
    # Guard and operations depth: cut protection, glass, power,
    # bands, stewards, disputes, backups, data rights, radios,
    # lone working, and hydration.
    "neck_guards",
    "shielding_glass",
    "standby_generator",
    "wristbands",
    "stewards",
    "chargebacks",
    "backups",
    "subject_access",
    "radios",
    "lone_working",
    "hydration_stations",
    # Growth: auctions, pricing, wifi, rainwater, photos, assets.
    "ice_auction",
    "dynamic_pricing",
    "guest_wifi",
    "rainwater",
    "team_photos",
    "asset_register",
    "equipment_lease",
    # Expansion: skateathon, film hire, polling, resale, snow, seeding.
    "charity_skateathon",
    "film_location",
    "polling_station",
    "ticket_resale",
    "snow_clearance",
    "tournament_seeding",
    # Horizon: laundry, grants, grease, PA, tours, activation,
    # and coach contracts.
    "kit_laundry",
    "grant_applications",
    "grease_interceptors",
    "public_address",
    "rink_tours",
    "sponsor_activation",
    "coach_contracts",
    # Venue depth: creche, blood drives, sensory room, esports,
    # kit repairs, cryotherapy, and laser shows.
    "creche",
    "blood_donation",
    "sensory_room",
    "esports_arena",
    "kit_repairs",
    "cryotherapy",
    "laser_show",
    # Venue depth next: broomball, jumbotron, cloakroom, apiary,
    # radon, vaccination clinic, and fireworks.
    "broomball",
    "jumbotron",
    "cloakroom",
    "apiary",
    "radon",
    "vaccination",
    "fireworks",
    # Venue depth final: climbing wall and the slices after it.
    "climbing_wall",
    "sauna",
    "archery",
    "tool_library",
    "hearing_tests",
    "farmers_market",
    "repair_cafe",
    # Community depth: chess, pottery, allotments, choir, fencing,
    # astronomy, and the seed library.
    "chess_club",
    "pottery_studio",
    "allotments",
    "choir",
    "fencing_club",
    "astronomy_club",
    "seed_library",
    # Community depth next: model railway, photography, book club,
    # coding club, textile studio, and indoor bowls.
    "model_railway",
    "photography_club",
    "book_club",
    "coding_club",
    "textile_studio",
    "indoor_bowls",
    # Community depth final: darts, bridge, angling, printmaking,
    # orienteering, and the woodwork shop.
    "darts_league",
    "bridge_club",
    "angling_club",
    "printmaking_studio",
    "orienteering_club",
    "woodwork_shop",
    # Workshop depth: glass, forge, leather, orchard, sailing.
    "glassblowing_studio",
    "blacksmith_forge",
    "leathercraft_workshop",
    "orchard_club",
    "sailing_club",
    # Gallery depth: ice sculpture, canoes, and minerals.
    "ice_sculpture",
    "canoe_club",
    "mineral_club",
    # Studio and field depth: calligraphy and metal detecting.
    "calligraphy_studio",
    "metal_detecting",
    # Field clubs: falconry and mycology.
    "falconry",
    "mycology",
    # Winter clubs: snowshoe, geocaching, triathlon, ice fishing.
    "snowshoe_club",
    "geocaching_club",
    "triathlon_club",
    "ice_fishing",
    # Word, lawn, and pong: scrabble, croquet, table tennis.
    "scrabble_club",
    "croquet_club",
    "table_tennis",
    # New clubs: rowing, badminton, ham radio, birdwatching, disc golf.
    "rowing_club",
    "badminton_club",
    "ham_radio_club",
    "birdwatching_club",
    "disc_golf",
    # Court, pool, and mat: squash, volleyball, weightlifting,
    # swimming, and judo.
    "squash_club",
    "volleyball_club",
    "weightlifting_club",
    "swimming_club",
    "judo_club",
    # Hall, ring, track, dojo, and lane: gymnastics, boxing,
    # athletics, karate, and bowling.
    "gymnastics_club",
    "boxing_club",
    "athletics_club",
    "karate_club",
    "bowling_club",
    # Cue, green, pitch, and court: snooker, golf, cricket,
    # and pickleball.
    "snooker_club",
    "golf_club",
    "cricket_club",
    "pickleball_club",
    # Stone, cube, try, and diamond: go, backgammon, rugby,
    # and baseball.
    "go_club",
    "backgammon_club",
    "rugby_club",
    "baseball_club",
    # Pass, corner, arc, and throw: netball, hockey, lacrosse,
    # and handball.
    "netball_club",
    "hockey_club",
    "lacrosse_club",
    "handball_club",
)
