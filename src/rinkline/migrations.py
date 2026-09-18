"""Append-only migration history, assembled from ordered parts.

Foundation migrations (1-15), operations migrations (16-23), and
slice migrations (24-29), and extra
slice migrations (30+) live in their own modules so each file stays
reviewable; this module is the single ordered sequence the database
applies. Each entry's SQL is checksum-pinned in
``schema_migrations`` when applied, so editing a shipped entry makes
existing databases refuse to open.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from rinkline.migrations_archery_tool_library import ARCHERY_TOOL_LIBRARY_ROWS
from rinkline.migrations_archives_mailing_rigging import ARCHIVES_MAILING_RIGGING_ROWS
from rinkline.migrations_climbing_sauna import CLIMBING_SAUNA_ROWS
from rinkline.migrations_clubhouse import CLUBHOUSE_ROWS
from rinkline.migrations_community import COMMUNITY_ROWS
from rinkline.migrations_community_last import COMMUNITY_LAST_ROWS
from rinkline.migrations_community_next import COMMUNITY_NEXT_ROWS
from rinkline.migrations_core_depth import CORE_DEPTH_ROWS
from rinkline.migrations_court_pool_mat import COURT_POOL_MAT_ROWS
from rinkline.migrations_cue_green_pitch_court import CUE_GREEN_PITCH_COURT_ROWS
from rinkline.migrations_darts_bridge_angling import DARTS_BRIDGE_ANGLING_ROWS
from rinkline.migrations_depth import DEPTH_ROWS
from rinkline.migrations_depth_next import DEPTH_NEXT_ROWS
from rinkline.migrations_expansion import EXPANSION_ROWS
from rinkline.migrations_extras import EXTRA_ROWS
from rinkline.migrations_fencing_astronomy_seed_library import FENCING_ASTRONOMY_SEED_LIBRARY_ROWS
from rinkline.migrations_field_clubs import FIELD_CLUB_ROWS
from rinkline.migrations_floor_boot_para_costumes import FLOOR_BOOT_PARA_COSTUMES_ROWS
from rinkline.migrations_foundation import FOUNDATION_ROWS
from rinkline.migrations_gallery import GALLERY_ROWS
from rinkline.migrations_governance import GOVERNANCE_ROWS
from rinkline.migrations_gritting_signage_weather_turnstiles import (
    GRITTING_SIGNAGE_WEATHER_TURNSTILES_ROWS,
)
from rinkline.migrations_growth import GROWTH_ROWS
from rinkline.migrations_guard_next import GUARD_NEXT_ROWS
from rinkline.migrations_hall_ring_track import HALL_RING_TRACK_ROWS
from rinkline.migrations_horizon import HORIZON_ROWS
from rinkline.migrations_ice_depth import ICE_DEPTH_ROWS
from rinkline.migrations_jerseys_vending_accounts_referrals import (
    JERSEYS_VENDING_ACCOUNTS_REFERRALS_ROWS,
)
from rinkline.migrations_karate_bowling import KARATE_BOWLING_ROWS
from rinkline.migrations_kitroom import KITROOM_ROWS
from rinkline.migrations_lighting_boards_seating_displays import (
    LIGHTING_BOARDS_SEATING_DISPLAYS_ROWS,
)
from rinkline.migrations_matchday import MATCHDAY_ROWS
from rinkline.migrations_matchday_next import MATCHDAY_NEXT_ROWS
from rinkline.migrations_more import MORE_ROWS
from rinkline.migrations_new_clubs import NEW_CLUB_ROWS
from rinkline.migrations_next import NEXT_ROWS
from rinkline.migrations_operations import OPERATIONS_ROWS
from rinkline.migrations_ops_next import OPS_NEXT_ROWS
from rinkline.migrations_orchard_sailing import ORCHARD_SAILING_ROWS
from rinkline.migrations_pa_tours_sponsors_coaches import PA_TOURS_SPONSORS_COACHES_ROWS
from rinkline.migrations_pass_corner_arc_throw import PASS_CORNER_ARC_THROW_ROWS
from rinkline.migrations_plant import PLANT_ROWS
from rinkline.migrations_plant_next import PLANT_NEXT_ROWS
from rinkline.migrations_plant_split import PLANT_SPLIT_ROWS
from rinkline.migrations_printmaking_orienteering_woodwork import (
    PRINTMAKING_ORIENTEERING_WOODWORK_ROWS,
)
from rinkline.migrations_radon_vaccination_fireworks import RADON_VACCINATION_FIREWORKS_ROWS
from rinkline.migrations_rainwater_photos_assets_leases import RAINWATER_PHOTOS_ASSETS_LEASES_ROWS
from rinkline.migrations_renewal import RENEWAL_ROWS
from rinkline.migrations_resale_snow_seeding import RESALE_SNOW_SEEDING_ROWS
from rinkline.migrations_ringette_skate_synchro_video import RINGETTE_SKATE_SYNCHRO_VIDEO_ROWS
from rinkline.migrations_rink_depth import RINK_DEPTH_ROWS
from rinkline.migrations_school_complaints_uniforms_blades import (
    SCHOOL_COMPLAINTS_UNIFORMS_BLADES_ROWS,
)
from rinkline.migrations_season import SEASON_ROWS
from rinkline.migrations_site import SITE_ROWS
from rinkline.migrations_slices import SLICE_ROWS
from rinkline.migrations_staff_ice_badges_suspensions import STAFF_ICE_BADGES_SUSPENSIONS_ROWS
from rinkline.migrations_stone_cube_try_diamond import STONE_CUBE_TRY_DIAMOND_ROWS
from rinkline.migrations_studio_field import STUDIO_FIELD_ROWS
from rinkline.migrations_subfloor_lighting_mascot_insurance import (
    SUBFLOOR_LIGHTING_MASCOT_INSURANCE_ROWS,
)
from rinkline.migrations_unique_indexes import UNIQUE_INDEX_ROWS
from rinkline.migrations_venue import VENUE_ROWS
from rinkline.migrations_venue_last import VENUE_LAST_ROWS
from rinkline.migrations_venue_next import VENUE_NEXT_ROWS
from rinkline.migrations_venue_split import VENUE_SPLIT_ROWS
from rinkline.migrations_winter_clubs import WINTER_CLUB_ROWS
from rinkline.migrations_word_lawn_pong import WORD_LAWN_PONG_ROWS
from rinkline.migrations_workshop import WORKSHOP_ROWS
from rinkline.migrations_workshop_next import WORKSHOP_NEXT_ROWS


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


_ROWS = (
    FOUNDATION_ROWS
    + OPERATIONS_ROWS
    + SLICE_ROWS
    + EXTRA_ROWS
    + MORE_ROWS
    + NEXT_ROWS
    + DEPTH_ROWS
    + LIGHTING_BOARDS_SEATING_DISPLAYS_ROWS
    + SEASON_ROWS
    + JERSEYS_VENDING_ACCOUNTS_REFERRALS_ROWS
    + PLANT_ROWS
    + PLANT_SPLIT_ROWS
    + SITE_ROWS
    + GRITTING_SIGNAGE_WEATHER_TURNSTILES_ROWS
    + RENEWAL_ROWS
    + CORE_DEPTH_ROWS
    + STAFF_ICE_BADGES_SUSPENSIONS_ROWS
    + RINK_DEPTH_ROWS
    + SCHOOL_COMPLAINTS_UNIFORMS_BLADES_ROWS
    + ARCHIVES_MAILING_RIGGING_ROWS
    + FLOOR_BOOT_PARA_COSTUMES_ROWS
    + ICE_DEPTH_ROWS
    + SUBFLOOR_LIGHTING_MASCOT_INSURANCE_ROWS
    + MATCHDAY_ROWS
    + RINGETTE_SKATE_SYNCHRO_VIDEO_ROWS
    + MATCHDAY_NEXT_ROWS
    + KITROOM_ROWS
    + PLANT_NEXT_ROWS
    + CLUBHOUSE_ROWS
    + GOVERNANCE_ROWS
    + DEPTH_NEXT_ROWS
    + GUARD_NEXT_ROWS
    + OPS_NEXT_ROWS
    + GROWTH_ROWS
    + RAINWATER_PHOTOS_ASSETS_LEASES_ROWS
    + EXPANSION_ROWS
    + RESALE_SNOW_SEEDING_ROWS
    + HORIZON_ROWS
    + PA_TOURS_SPONSORS_COACHES_ROWS
    + VENUE_ROWS
    + VENUE_SPLIT_ROWS
    + VENUE_NEXT_ROWS
    + RADON_VACCINATION_FIREWORKS_ROWS
    + CLIMBING_SAUNA_ROWS
    + ARCHERY_TOOL_LIBRARY_ROWS
    + VENUE_LAST_ROWS
    + COMMUNITY_ROWS
    + FENCING_ASTRONOMY_SEED_LIBRARY_ROWS
    + COMMUNITY_NEXT_ROWS
    + COMMUNITY_LAST_ROWS
    + DARTS_BRIDGE_ANGLING_ROWS
    + PRINTMAKING_ORIENTEERING_WOODWORK_ROWS
    + WORKSHOP_ROWS
    + WORKSHOP_NEXT_ROWS
    + ORCHARD_SAILING_ROWS
    + GALLERY_ROWS
    + STUDIO_FIELD_ROWS
    + FIELD_CLUB_ROWS
    + WINTER_CLUB_ROWS
    + NEW_CLUB_ROWS
    + WORD_LAWN_PONG_ROWS
    + COURT_POOL_MAT_ROWS
    + HALL_RING_TRACK_ROWS
    + KARATE_BOWLING_ROWS
    + CUE_GREEN_PITCH_COURT_ROWS
    + STONE_CUBE_TRY_DIAMOND_ROWS
    + PASS_CORNER_ARC_THROW_ROWS
    + UNIQUE_INDEX_ROWS
)

MIGRATIONS: tuple[Migration, ...] = tuple(Migration(*row) for row in _ROWS)
