"""Admin commands, with the manager groups beside them.

Manager commands read registers of names, move money out, or change
safety and pricing state; admin is reserved for the actor registry
itself. Grouped by noun with every verb named explicitly — no
wildcards — and expanded by ``permissions`` into the flat map that
is pinned in both directions against the command registry. A verb
appearing here must never also appear in ``permissions_public``;
``assert_permission_map`` refuses a command listed under two roles.
"""

from __future__ import annotations

from rinkline.permissions_manager import MANAGER_GROUPS as _MANAGER_GROUPS
from rinkline.permissions_manager_clubs import MANAGER_CLUB_GROUPS
from rinkline.permissions_manager_operations import MANAGER_OPERATION_GROUPS

MANAGER_GROUPS: dict[str, str] = {
    **_MANAGER_GROUPS,
    **MANAGER_OPERATION_GROUPS,
    **MANAGER_CLUB_GROUPS,
}

ADMIN_GROUPS: dict[str, str] = {
    "actors": "add deactivate",
    "safeguarding": "bar bars cases close lift-bar",
    # The audit log names actors and commands; reading or pruning
    # it is admin-only, never manager.
    "system": "audit audit-prune",
    # Backup locations and data-rights registers are admin-only.
    "backups": "drill position prune record register summary",
    "subjectaccess": "extend fulfil lodge overdue refuse requests summary verify withdraw",
}
