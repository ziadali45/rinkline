"""Referrals: members bringing members, rewards without farming.

Rules unique to this slice:
- A code belongs to one member and pays a fixed reward, recorded
  on the code at creation. Changing the going rate later does not
  change what an existing code promised.
- Self-referral is refused by email identity, and one referred
  email can be claimed once across every code: the first code to
  register a newcomer owns the claim, later claims are conflicts.
- A referral qualifies only on a real first purchase at or above
  the qualifying threshold, recorded with its date and amount.
  Qualification issues the reward credit in the same transaction,
  expiring after a fixed life if unredeemed.
- Rewards redeem once, whole, against the desk; an expired reward
  stays expired and visible in the summary as breakage, not
  quietly deleted.
- The scheme rules are viewer-safe. Creating codes and recording
  referrals need an operator; qualifying, redeeming, expiring,
  and the member-level summary need a manager.
"""

from __future__ import annotations

import re
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

QUALIFYING_SPEND_CENTS = 2_500
REWARD_LIFE_DAYS = 180
DEFAULT_REWARD_CENTS = 1_000
_CODE_RE = re.compile(r"[A-Z]{3}-[A-Z0-9]{4}")


def normalise_code(raw: str) -> str:
    """Canonical referral code shape, or a typed refusal."""
    code = raw.strip().upper()
    if not _CODE_RE.fullmatch(code):
        raise ValidationError(f"referral code must look like ABC-1234: {raw!r}")
    return code


def reward_expiry(issued_at: str) -> str:
    """Exact expiry instant for a reward issued at a date."""
    return format_ts(parse_ts(issued_at, "issued_at") + timedelta(days=REWARD_LIFE_DAYS))


def _validate_code(_store: Store, values: Record) -> None:
    normalise_code(str(values["code"]))
    if int(values["reward_cents"]) < 1:
        raise ValidationError("reward_cents must be at least 1")


def _validate_referral(store: Store, values: Record) -> None:
    code = store.get("referral_codes", int(values["code_id"]))
    if "id" not in values:
        if code["status"] != "active":
            raise ConflictError(f"referral code {code['code']} is {code['status']}")
        if str(values["referred_email"]).lower() == str(code["owner_email"]).lower():
            raise ValidationError("a member cannot refer themselves")
        for other in store.list("referrals"):
            if str(other["referred_email"]).lower() == str(values["referred_email"]).lower():
                raise ConflictError(
                    f"{values['referred_email']} was already referred under another code"
                )
    if values["status"] == "qualified":
        if not values.get("qualified_at"):
            raise ValidationError("qualified referrals need qualified_at")
        if int(values["first_spend_cents"]) < QUALIFYING_SPEND_CENTS:
            raise ValidationError(
                f"qualifying spend must be at least {QUALIFYING_SPEND_CENTS} cents"
            )


def _validate_reward(store: Store, values: Record) -> None:
    referral = store.get("referrals", int(values["referral_id"]))
    if referral["status"] != "qualified" and "id" not in values:
        raise ConflictError("rewards issue only for qualified referrals")
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["issued_at"])):
        raise ValidationError("reward expires_at must be after issued_at")
    if values["status"] == "redeemed" and not values.get("redeemed_at"):
        raise ValidationError("redeemed rewards need redeemed_at")


CODE_SPEC = Spec(
    table="referral_codes",
    fields=(
        text("owner_name", max_length=80),
        email("owner_email"),
        text("code", max_length=12),
        money("reward_cents", default=DEFAULT_REWARD_CENTS),
        stamp("issued_at"),
        count("max_referrals", minimum=1, maximum=10_000, default=50),
        status("active", ("active", "paused", "retired")),
    ),
    unique=("code",),
    transitions={"active": ("paused", "retired"), "paused": ("active", "retired")},
    validate=_validate_code,
)

REFERRAL_SPEC = Spec(
    table="referrals",
    fields=(
        ref("code_id"),
        text("referred_name", max_length=80),
        email("referred_email"),
        stamp("signed_up_at"),
        stamp("qualified_at", required=False),
        money("first_spend_cents", default=0),
        status("pending", ("pending", "qualified", "rejected")),
    ),
    transitions={"pending": ("qualified", "rejected")},
    validate=_validate_referral,
)

REWARD_SPEC = Spec(
    table="referral_rewards",
    fields=(
        ref("referral_id"),
        text("beneficiary_email", max_length=120),
        stamp("issued_at"),
        stamp("expires_at"),
        money("amount_cents"),
        stamp("redeemed_at", required=False),
        status("issued", ("issued", "redeemed", "expired")),
    ),
    transitions={"issued": ("redeemed", "expired")},
    validate=_validate_reward,
)

SPECS = {spec.table: spec for spec in (CODE_SPEC, REFERRAL_SPEC, REWARD_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Scheme rules; viewer-safe."""
    return {
        "qualifying_spend_cents": QUALIFYING_SPEND_CENTS,
        "reward_life_days": REWARD_LIFE_DAYS,
        "default_reward_cents": DEFAULT_REWARD_CENTS,
        "code_shape": "ABC-1234",
    }


@commands.options("owner_name", "owner_email", "code", "issued_at", "reward_cents", "max_referrals")
def create_code(ctx: commands.Context, args: commands.Args) -> Record:
    """Create one member's referral code at the promised rate."""
    commands.require_date(args, "issued_at")
    values: Record = {
        "owner_name": commands.require(args, "owner_name"),
        "owner_email": commands.require(args, "owner_email"),
        "code": normalise_code(commands.require(args, "code")),
        "issued_at": args["issued_at"],
    }
    if "reward_cents" in args:
        values["reward_cents"] = commands.require_int(args, "reward_cents")
    if "max_referrals" in args:
        values["max_referrals"] = commands.require_int(args, "max_referrals")
    return ctx.store.create("referral_codes", values)


list_codes = commands.lister("referral_codes", order="issued_at", filters=("status",))
list_referrals = commands.lister("referrals", order="signed_up_at", filters=("status",))


@commands.options("code", "referred_name", "referred_email", "signed_up_at")
def register(ctx: commands.Context, args: commands.Args) -> Record:
    """Register a newcomer under a code, first claim wins."""
    code_text = normalise_code(commands.require(args, "code"))
    code = ctx.store.find("referral_codes", code=code_text)
    if code is None:
        raise ConflictError(f"referral code {code_text} does not exist")
    claimed = ctx.store.count("referrals", {"code_id": code["id"]})
    if claimed >= int(code["max_referrals"]):
        raise ConflictError(f"code {code_text} has reached its referral cap")
    commands.require_date(args, "signed_up_at")
    return ctx.store.create(
        "referrals",
        {
            "code_id": code["id"],
            "referred_name": commands.require(args, "referred_name"),
            "referred_email": commands.require(args, "referred_email"),
            "signed_up_at": args["signed_up_at"],
        },
    )


@commands.options("id", "qualified_at", "first_spend_cents")
def qualify(ctx: commands.Context, args: commands.Args) -> Record:
    """Qualify on first spend and issue both rewards (manager)."""
    entry = commands.get_guarded(ctx, "referrals", args, ("pending",), "referral #{id} is {status}")
    code = ctx.store.get("referral_codes", int(entry["code_id"]))
    spend = commands.require_int(args, "first_spend_cents")
    commands.require_date(args, "qualified_at")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "referrals",
            int(entry["id"]),
            "qualified",
            {"qualified_at": args["qualified_at"], "first_spend_cents": spend},
        )
        rewards = []
        for beneficiary in (code["owner_email"], entry["referred_email"]):
            rewards.append(
                ctx.store.create(
                    "referral_rewards",
                    {
                        "referral_id": entry["id"],
                        "beneficiary_email": beneficiary,
                        "issued_at": args["qualified_at"],
                        "expires_at": reward_expiry(args["qualified_at"]),
                        "amount_cents": code["reward_cents"],
                    },
                )
            )
    done["rewards_issued"] = len(rewards)
    done["reward_cents_each"] = code["reward_cents"]
    return done


@commands.options("id", "at")
def reject(ctx: commands.Context, args: commands.Args) -> Record:
    """Reject a pending referral at an explicit date (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition("referrals", commands.require_int(args, "id"), "rejected")


@commands.options("id", "redeemed_at")
def redeem_reward(ctx: commands.Context, args: commands.Args) -> Record:
    """Redeem one whole reward before its expiry (manager)."""
    entry = commands.get_guarded(
        ctx, "referral_rewards", args, ("issued",), "reward #{id} is {status}"
    )
    redeemed = commands.require_date(args, "redeemed_at")
    if redeemed >= parse_ts(str(entry["expires_at"])):
        raise ValidationError("reward has expired")
    return ctx.store.transition(
        "referral_rewards", int(entry["id"]), "redeemed", {"redeemed_at": args["redeemed_at"]}
    )


@commands.options("at")
def expire_rewards(ctx: commands.Context, args: commands.Args) -> Record:
    """Expire unredeemed rewards past their life (manager)."""
    at = commands.require_date(args, "at")
    expired = 0
    breakage = 0
    with ctx.store.transaction():
        due = ctx.store.list_between(
            "referral_rewards",
            "expires_at",
            "0001-01-01T00:00:00Z",
            format_ts(at),
            where={"status": "issued"},
        )
        for reward in due:
            ctx.store.transition("referral_rewards", int(reward["id"]), "expired")
            expired += 1
            breakage += int(reward["amount_cents"])
    return {"expired_rewards": expired, "breakage_cents": breakage}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Referral funnel and reward liability (manager)."""
    referrals = commands.window_rows(ctx.store, "referrals", "signed_up_at", args)
    rewards = ctx.store.list("referral_rewards")
    return {
        "referrals": len(referrals),
        "qualified": sum(1 for row in referrals if row["status"] == "qualified"),
        "pending": sum(1 for row in referrals if row["status"] == "pending"),
        "rewards_issued_cents": sum(int(row["amount_cents"]) for row in rewards),
        "rewards_redeemed_cents": sum(
            int(row["amount_cents"]) for row in rewards if row["status"] == "redeemed"
        ),
        "rewards_outstanding_cents": sum(
            int(row["amount_cents"]) for row in rewards if row["status"] == "issued"
        ),
        "breakage_cents": sum(
            int(row["amount_cents"]) for row in rewards if row["status"] == "expired"
        ),
    }


COMMANDS = (
    commands.cmd("referrals catalogue", "Scheme rules.", catalogue),
    commands.cmd("referrals code-create", "Create a referral code.", create_code),
    commands.cmd("referrals codes", "List codes (manager).", list_codes),
    commands.cmd("referrals register", "Register a referred newcomer.", register),
    commands.cmd("referrals list", "List referrals (manager).", list_referrals),
    commands.cmd("referrals qualify", "Qualify and issue rewards (manager).", qualify),
    commands.cmd("referrals reject", "Reject a referral (manager).", reject),
    commands.cmd("referrals redeem", "Redeem a reward (manager).", redeem_reward),
    commands.cmd("referrals expire", "Expire old rewards (manager).", expire_rewards),
    commands.cmd("referrals summary", "Referral summary (manager).", summary),
)
