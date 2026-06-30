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

from rinkline.migrations_clubhouse import CLUBHOUSE_ROWS
from rinkline.migrations_community import COMMUNITY_ROWS
from rinkline.migrations_community_final import COMMUNITY_FINAL_ROWS
from rinkline.migrations_community_final_late import COMMUNITY_FINAL_LATE_ROWS
from rinkline.migrations_community_last import COMMUNITY_LAST_ROWS
from rinkline.migrations_community_late import COMMUNITY_LATE_ROWS
from rinkline.migrations_community_next import COMMUNITY_NEXT_ROWS
from rinkline.migrations_core_depth import CORE_DEPTH_ROWS
from rinkline.migrations_core_depth_late import CORE_DEPTH_LATE_ROWS
from rinkline.migrations_court_pool_mat import COURT_POOL_MAT_ROWS
from rinkline.migrations_cue_green_pitch_court import CUE_GREEN_PITCH_COURT_ROWS
from rinkline.migrations_depth import DEPTH_ROWS
from rinkline.migrations_depth_late import DEPTH_LATE_ROWS
from rinkline.migrations_depth_next import DEPTH_NEXT_ROWS
from rinkline.migrations_expansion import EXPANSION_ROWS
from rinkline.migrations_expansion_late import EXPANSION_LATE_ROWS
from rinkline.migrations_extras import EXTRA_ROWS
from rinkline.migrations_field_clubs import FIELD_CLUB_ROWS
from rinkline.migrations_foundation import FOUNDATION_ROWS
from rinkline.migrations_gallery import GALLERY_ROWS
from rinkline.migrations_governance import GOVERNANCE_ROWS
from rinkline.migrations_growth import GROWTH_ROWS
from rinkline.migrations_growth_late import GROWTH_LATE_ROWS
from rinkline.migrations_guard_next import GUARD_NEXT_ROWS
from rinkline.migrations_hall_ring_track import HALL_RING_TRACK_ROWS
from rinkline.migrations_hall_ring_track_late import HALL_RING_TRACK_LATE_ROWS
from rinkline.migrations_horizon import HORIZON_ROWS
from rinkline.migrations_horizon_late import HORIZON_LATE_ROWS
from rinkline.migrations_ice_depth import ICE_DEPTH_ROWS
from rinkline.migrations_ice_depth_late import ICE_DEPTH_LATE_ROWS
from rinkline.migrations_kitroom import KITROOM_ROWS
from rinkline.migrations_matchday import MATCHDAY_ROWS
from rinkline.migrations_matchday_late import MATCHDAY_LATE_ROWS
from rinkline.migrations_matchday_next import MATCHDAY_NEXT_ROWS
from rinkline.migrations_more import MORE_ROWS
from rinkline.migrations_new_clubs import NEW_CLUB_ROWS
from rinkline.migrations_next import NEXT_ROWS
from rinkline.migrations_operations import OPERATIONS_ROWS
from rinkline.migrations_ops_next import OPS_NEXT_ROWS
from rinkline.migrations_pass_corner_arc_throw import PASS_CORNER_ARC_THROW_ROWS
from rinkline.migrations_plant import PLANT_ROWS
from rinkline.migrations_plant_next import PLANT_NEXT_ROWS
from rinkline.migrations_plant_split import PLANT_SPLIT_ROWS
from rinkline.migrations_renewal import RENEWAL_ROWS
from rinkline.migrations_rink_depth import RINK_DEPTH_ROWS
from rinkline.migrations_rink_depth_final import RINK_DEPTH_FINAL_ROWS
from rinkline.migrations_rink_depth_final_late import RINK_DEPTH_FINAL_LATE_ROWS
from rinkline.migrations_rink_depth_late import RINK_DEPTH_LATE_ROWS
from rinkline.migrations_season import SEASON_ROWS
from rinkline.migrations_season_late import SEASON_LATE_ROWS
from rinkline.migrations_site import SITE_ROWS
from rinkline.migrations_site_late import SITE_LATE_ROWS
from rinkline.migrations_slices import SLICE_ROWS
from rinkline.migrations_stone_cube_try_diamond import STONE_CUBE_TRY_DIAMOND_ROWS
from rinkline.migrations_studio_field import STUDIO_FIELD_ROWS
from rinkline.migrations_venue import VENUE_ROWS
from rinkline.migrations_venue_final import VENUE_FINAL_ROWS
from rinkline.migrations_venue_final_late import VENUE_FINAL_LATE_ROWS
from rinkline.migrations_venue_last import VENUE_LAST_ROWS
from rinkline.migrations_venue_late import VENUE_LATE_ROWS
from rinkline.migrations_venue_next import VENUE_NEXT_ROWS
from rinkline.migrations_venue_split import VENUE_SPLIT_ROWS
from rinkline.migrations_winter_clubs import WINTER_CLUB_ROWS
from rinkline.migrations_word_lawn_pong import WORD_LAWN_PONG_ROWS
from rinkline.migrations_workshop import WORKSHOP_ROWS
from rinkline.migrations_workshop_late import WORKSHOP_LATE_ROWS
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
    + DEPTH_LATE_ROWS
    + SEASON_ROWS
    + SEASON_LATE_ROWS
    + PLANT_ROWS
    + PLANT_SPLIT_ROWS
    + SITE_ROWS
    + SITE_LATE_ROWS
    + RENEWAL_ROWS
    + CORE_DEPTH_ROWS
    + CORE_DEPTH_LATE_ROWS
    + RINK_DEPTH_ROWS
    + RINK_DEPTH_LATE_ROWS
    + RINK_DEPTH_FINAL_ROWS
    + RINK_DEPTH_FINAL_LATE_ROWS
    + ICE_DEPTH_ROWS
    + ICE_DEPTH_LATE_ROWS
    + MATCHDAY_ROWS
    + MATCHDAY_LATE_ROWS
    + MATCHDAY_NEXT_ROWS
    + KITROOM_ROWS
    + PLANT_NEXT_ROWS
    + CLUBHOUSE_ROWS
    + GOVERNANCE_ROWS
    + DEPTH_NEXT_ROWS
    + GUARD_NEXT_ROWS
    + OPS_NEXT_ROWS
    + GROWTH_ROWS
    + GROWTH_LATE_ROWS
    + EXPANSION_ROWS
    + EXPANSION_LATE_ROWS
    + HORIZON_ROWS
    + HORIZON_LATE_ROWS
    + VENUE_ROWS
    + VENUE_SPLIT_ROWS
    + VENUE_NEXT_ROWS
    + VENUE_LATE_ROWS
    + VENUE_FINAL_ROWS
    + VENUE_FINAL_LATE_ROWS
    + VENUE_LAST_ROWS
    + COMMUNITY_ROWS
    + COMMUNITY_LATE_ROWS
    + COMMUNITY_NEXT_ROWS
    + COMMUNITY_LAST_ROWS
    + COMMUNITY_FINAL_ROWS
    + COMMUNITY_FINAL_LATE_ROWS
    + WORKSHOP_ROWS
    + WORKSHOP_NEXT_ROWS
    + WORKSHOP_LATE_ROWS
    + GALLERY_ROWS
    + STUDIO_FIELD_ROWS
    + FIELD_CLUB_ROWS
    + WINTER_CLUB_ROWS
    + NEW_CLUB_ROWS
    + WORD_LAWN_PONG_ROWS
    + COURT_POOL_MAT_ROWS
    + HALL_RING_TRACK_ROWS
    + HALL_RING_TRACK_LATE_ROWS
    + CUE_GREEN_PITCH_COURT_ROWS
    + STONE_CUBE_TRY_DIAMOND_ROWS
    + PASS_CORNER_ARC_THROW_ROWS
)

MIGRATIONS: tuple[Migration, ...] = tuple(Migration(*row) for row in _ROWS)
