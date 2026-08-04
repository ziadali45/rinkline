"""Access fobs and physical keys: who can open what, until when.

Rules unique to this slice:
- Every credential names its holder and the zones it opens; the
  plant room and box office are restricted zones. The ``keys
  issue`` verb itself is manager-only in the permission map, and
  the handler re-checks restricted zones against that same map
  entry as defence in depth, so the two rules cannot drift apart.
  Zone strings are validated against the catalogue, never free
  text.
- Credentials expire. Issue requires an explicit expiry no more
  than a year out, renewal extends from the old expiry (not from
  whenever someone remembers), and the expiring list is a manager
  report because it names holders.
- One holder holds at most three live credentials, so a lost fob
  cannot be quietly replaced forever; a lost credential is
  deactivated in the same write that records the loss fee, and a
  deactivated credential can never be reactivated — a fresh one
  is issued with a fresh code.
- Holder names and emails are personal data: register and audit
  are manager-only. The zone catalogue is viewer-safe.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.permissions import PERMISSION_MAP, ROLE_RANK
from rinkline.store import Record, Spec, Store, email, money, specs_of, stamp, status, text

ZONES = ("concourse", "rink_side", "changing", "plant_room", "box_office", "store_room")
RESTRICTED_ZONES = ("plant_room", "box_office")
KINDS = ("fob", "physical_key", "pin_card")
MAX_LIVE_PER_HOLDER = 3
MAX_VALIDITY_DAYS = 365
LOST_FEE_CENTS = {"fob": 1_500, "physical_key": 4_000, "pin_card": 800}


def parse_zones(raw: str) -> tuple[str, ...]:
    """Validate a comma-separated zone list against the catalogue."""
    zones = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not zones:
        raise ValidationError("zones must name at least one zone")
    unknown = [zone for zone in zones if zone not in ZONES]
    if unknown:
        raise ValidationError(f"unknown zone(s): {', '.join(unknown)}")
    if len(set(zones)) != len(zones):
        raise ValidationError("zones must not repeat a zone")
    return zones


def is_restricted(zones: tuple[str, ...]) -> bool:
    return any(zone in RESTRICTED_ZONES for zone in zones)


def _validate_credential(store: Store, values: Record) -> None:
    zones = parse_zones(str(values["zones"]))
    values["zones"] = ",".join(zones)
    issued = parse_ts(str(values["issued_at"]), "issued_at")
    expires = parse_ts(str(values["expires_at"]), "expires_at")
    if expires <= issued:
        raise ValidationError("credential must expire after it is issued")
    if expires - issued > timedelta(days=MAX_VALIDITY_DAYS):
        raise ValidationError(f"credentials run at most {MAX_VALIDITY_DAYS} days")
    if values["status"] != "active":
        return
    live = [
        row
        for row in store.list("access_credentials", where={"holder_email": values["holder_email"]})
        if row["status"] == "active" and values.get("id") != row["id"]
    ]
    if len(live) >= MAX_LIVE_PER_HOLDER:
        raise ConflictError(f"holder already has {MAX_LIVE_PER_HOLDER} live credentials")


CREDENTIAL_SPEC = Spec(
    table="access_credentials",
    fields=(
        text("code", max_length=24),
        text("kind", choices=KINDS),
        text("holder_name", max_length=60),
        email("holder_email"),
        text("zones", max_length=120),
        stamp("issued_at"),
        stamp("expires_at"),
        stamp("closed_at", required=False),
        money("lost_fee_cents", default=0),
        status("active", ("active", "returned", "lost", "deactivated", "expired")),
    ),
    unique=("code",),
    transitions={"active": ("returned", "lost", "deactivated", "expired")},
    validate=_validate_credential,
)

SPECS = specs_of(CREDENTIAL_SPEC)


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Zones, kinds, and caps; no holders, viewer-safe."""
    return {
        "zones": list(ZONES),
        "restricted_zones": list(RESTRICTED_ZONES),
        "kinds": list(KINDS),
        "max_live_per_holder": MAX_LIVE_PER_HOLDER,
        "max_validity_days": MAX_VALIDITY_DAYS,
        "lost_fee_cents": dict(LOST_FEE_CENTS),
    }


list_credentials = commands.lister(
    "access_credentials", order="holder_name", filters=("kind", "status")
)
show_credential = commands.shower("access_credentials")


@commands.options("code", "kind", "holder_name", "holder_email", "zones", "issued_at", "expires_at")
def issue(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue a credential; restricted zones re-check the permission map.

    The CLI already gated ``keys issue`` through the permission
    map; a restricted zone re-derives its floor from that same
    entry (manager today) instead of spelling roles inline, so a
    map change moves both gates together and an unknown role
    fails closed. Non-restricted issue adds no second gate here.
    """
    zones = parse_zones(commands.require(args, "zones"))
    floor = ROLE_RANK[PERMISSION_MAP["keys issue"]]
    if is_restricted(zones) and ROLE_RANK.get(ctx.actor.role, -1) < floor:
        raise ConflictError("restricted-zone credentials need a manager to issue")
    return ctx.store.create(
        "access_credentials",
        {
            "code": commands.require(args, "code"),
            "kind": commands.require(args, "kind"),
            "holder_name": commands.require(args, "holder_name"),
            "holder_email": commands.require(args, "holder_email"),
            "zones": ",".join(zones),
            "issued_at": commands.require(args, "issued_at"),
            "expires_at": commands.require(args, "expires_at"),
        },
    )


def _close(ctx: commands.Context, args: commands.Args, target: str) -> Record:
    entry = commands.get_guarded(
        ctx, "access_credentials", args, ("active",), "credential #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["issued_at"])):
        raise ValidationError("closure is before the credential was issued")
    extra: Record = {"closed_at": args["at"]}
    if target == "lost":
        extra["lost_fee_cents"] = LOST_FEE_CENTS[str(entry["kind"])]
    if target == "expired" and at < parse_ts(str(entry["expires_at"])):
        raise ConflictError("credential has not reached its expiry yet")
    return ctx.store.transition("access_credentials", int(entry["id"]), target, extra)


@commands.options("id", "at")
def mark_returned(ctx: commands.Context, args: commands.Args) -> Record:
    return _close(ctx, args, "returned")


@commands.options("id", "at")
def mark_lost(ctx: commands.Context, args: commands.Args) -> Record:
    """Lost means deactivated at once, with the replacement fee."""
    return _close(ctx, args, "lost")


@commands.options("id", "at")
def deactivate(ctx: commands.Context, args: commands.Args) -> Record:
    return _close(ctx, args, "deactivated")


@commands.options("id", "at")
def expire(ctx: commands.Context, args: commands.Args) -> Record:
    return _close(ctx, args, "expired")


@commands.options("id", "days", "at")
def renew(ctx: commands.Context, args: commands.Args) -> Record:
    """Extend expiry from the old expiry, capped at one year total."""
    entry = commands.get_guarded(
        ctx, "access_credentials", args, ("active",), "credential #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    days = commands.require_int(args, "days")
    if not 1 <= days <= MAX_VALIDITY_DAYS:
        raise ValidationError(f"days must be 1-{MAX_VALIDITY_DAYS}: {days}")
    if at >= parse_ts(str(entry["expires_at"])):
        raise ConflictError("credential already expired; issue a fresh one")
    issued = parse_ts(str(entry["issued_at"]))
    new_expiry = parse_ts(str(entry["expires_at"])) + timedelta(days=days)
    if new_expiry - issued > timedelta(days=MAX_VALIDITY_DAYS):
        raise ValidationError(
            f"renewal would pass {MAX_VALIDITY_DAYS} days from issue; reissue instead"
        )
    return ctx.store.update(
        "access_credentials", int(entry["id"]), {"expires_at": format_ts(new_expiry)}
    )


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Active credentials expiring within N days (manager)."""
    at, _days, horizon = commands.horizon(args)
    # The expiry window bounds the scan in SQL (half-open, widened
    # one second so the inclusive horizon survives); the exact
    # comparison below still decides, over candidates only.
    candidates = ctx.store.list_between(
        "access_credentials",
        "expires_at",
        format_ts(at),
        format_ts(horizon + timedelta(seconds=1)),
        where={"status": "active"},
    )
    rows: list[Record] = []
    for row in candidates:
        expires = parse_ts(str(row["expires_at"]))
        if at <= expires <= horizon:
            row["days_left"] = (expires - at).days
            row["restricted"] = is_restricted(parse_zones(str(row["zones"])))
            rows.append(row)
    return sorted(rows, key=lambda row: (str(row["expires_at"]), int(row["id"])))


@commands.options("zone")
def holders(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Who can open one zone right now in the register (manager)."""
    zone = commands.require(args, "zone")
    if zone not in ZONES:
        raise ValidationError(f"unknown zone {zone!r}")
    # Zone membership is an element match on the stored list,
    # decided in SQL; only holders of this zone leave the store.
    return ctx.store.list_csv_contains(
        "access_credentials", "zones", zone, where={"status": "active"}
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "access_credentials", "issued_at", args)
    active = [row for row in rows if row["status"] == "active"]
    return {
        "issued": len(rows),
        "by_status": commands.by_status(rows),
        "active_restricted": sum(
            1 for row in active if is_restricted(parse_zones(str(row["zones"])))
        ),
        "lost_fees_cents": sum(int(row["lost_fee_cents"]) for row in rows),
        "holders": len({str(row["holder_email"]) for row in rows}),
    }


COMMANDS = (
    commands.cmd("keys catalogue", "Zones, kinds, and caps.", catalogue),
    commands.cmd("keys issue", "Issue a credential (manager).", issue),
    commands.cmd("keys list", "List credentials (holders, manager).", list_credentials),
    commands.cmd("keys show", "Show one credential (manager).", show_credential),
    commands.cmd("keys returned", "Record a returned credential.", mark_returned),
    commands.cmd("keys lost", "Mark lost; deactivates and fees.", mark_lost),
    commands.cmd("keys deactivate", "Deactivate a credential (manager).", deactivate),
    commands.cmd("keys expire", "Close an expired credential.", expire),
    commands.cmd("keys renew", "Extend expiry within the year cap.", renew),
    commands.cmd("keys expiring", "Credentials expiring soon (manager).", expiring),
    commands.cmd("keys holders", "Who can open a zone (manager).", holders),
    commands.cmd("keys summary", "Credential totals (manager).", summary),
)
