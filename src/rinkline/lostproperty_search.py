"""Lost-property search, ageing, and location transfers.

Word matching, claim deadlines, ageing buckets, and the transfer trail;
``lostproperty`` keeps claim/disposal commands and re-exports these.
"""

from __future__ import annotations

import re
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record

KEEP_DAYS = {
    "documents": 30,
    "electronics": 60,
    "skate": 90,
    "clothing": 90,
    "other": 90,
}
DISPOSAL_ROUTE = {
    "clothing": "donated",
    "skate": "donated",
    "documents": "disposed",
    "electronics": "disposed",
    "other": "disposed",
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def claim_deadline(category: str, found_at: str) -> str:
    try:
        days = KEEP_DAYS[category]
    except KeyError:
        raise ValidationError(f"unknown lost-property category {category!r}") from None
    return format_ts(parse_ts(found_at, "found_at") + timedelta(days=days))


def tokens(raw: str) -> list[str]:
    return [token for token in _TOKEN_RE.findall(raw.lower()) if len(token) >= 3]


def match_score(item: Record, query_tokens: list[str]) -> int:
    """Weighted word match: category 3, description 2, location 1."""
    score = 0
    description = set(tokens(str(item["description"])))
    location = set(tokens(str(item["found_location"])))
    for token in query_tokens:
        if token == item["category"]:
            score += 3
        if token in description:
            score += 2
        if token in location:
            score += 1
    return score


def ageing_bucket(deadline: str, at: str) -> str:
    """Which planning bucket a stored item sits in at a given date."""
    days_left = (parse_ts(deadline) - parse_ts(at, "at")).days
    if days_left < 0:
        return "overdue"
    if days_left <= 7:
        return "due_within_7_days"
    if days_left <= 30:
        return "due_within_30_days"
    return "later"


@commands.options("query", "category")
def search(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Stored items matching claimant words, best match first."""
    query_tokens = tokens(commands.require(args, "query"))
    if not query_tokens:
        raise ValidationError("query needs a word of at least 3 characters")
    where: dict[str, object] = {"status": "stored"}
    if "category" in args:
        where["category"] = args["category"]
    # Candidates are bounded in SQL by the match predicates: a
    # score above zero needs a query word in the category,
    # description, or location, so only rows containing one are
    # loaded and scored. Substring candidates the word scorer
    # rejects (``glove`` in ``gloves``) keep the output identical.
    candidates = ctx.store.list_text_contains_any(
        "lost_items",
        ("category", "description", "found_location"),
        tuple(dict.fromkeys(query_tokens)),
        where=where,
        order="found_at",
    )
    scored = []
    for item in candidates:
        score = match_score(item, query_tokens)
        if score > 0:
            item["match_score"] = score
            scored.append(item)
    scored.sort(key=lambda row: (-int(row["match_score"]), str(row["found_at"])))
    return scored


@commands.options("id", "to_location", "transferred_at", "reason")
def transfer(ctx: commands.Context, args: commands.Args) -> Record:
    """Move a stored item; the trail row and location commit together."""
    item = ctx.store.get("lost_items", commands.require_int(args, "id"))
    with ctx.store.transaction():
        moved = ctx.store.create(
            "lost_transfers",
            {
                "item_id": item["id"],
                "from_location": item["found_location"],
                "to_location": commands.require(args, "to_location"),
                "transferred_at": commands.require(args, "transferred_at"),
                "transferred_by": ctx.actor.name,
                "reason": args.get("reason", ""),
            },
        )
        ctx.store.update("lost_items", int(item["id"]), {"found_location": moved["to_location"]})
    return moved


@commands.options("at")
def ageing(ctx: commands.Context, args: commands.Args) -> Record:
    """Stored items bucketed by days to deadline at an explicit date.

    The buckets are counted in SQL, never by loading the register:
    ``ageing_bucket`` floors whole days, so overdue is a deadline
    before ``at``, due within 7 days runs to ``at`` + 8 days
    exclusive, due within 30 to ``at`` + 31 exclusive, and later is
    the remainder. Cumulative deadline counts give each bucket by
    subtraction, categories group in SQL, and only the oldest row
    is fetched.
    """
    at = commands.require(args, "at")
    moment = parse_ts(at, "at")
    stored_where = {"status": "stored"}

    def due_before(days: int) -> int:
        return ctx.store.count_compared(
            "lost_items",
            "claim_deadline",
            "<",
            format_ts(moment + timedelta(days=days)),
            where=stored_where,
        )

    overdue = due_before(0)
    within_7 = due_before(8)
    within_30 = due_before(31)
    stored = ctx.store.count("lost_items", stored_where)
    oldest = ctx.store.list("lost_items", where=stored_where, order="found_at", limit=1)
    return {
        "at": at,
        "stored": stored,
        "buckets": {
            "overdue": overdue,
            "due_within_7_days": within_7 - overdue,
            "due_within_30_days": within_30 - within_7,
            "later": stored - within_30,
        },
        "by_category": ctx.store.group_counts("lost_items", "category", stored_where),
        "oldest_found_at": oldest[0]["found_at"] if oldest else None,
    }


@commands.options("at")
def sweep(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Stored items past their claim deadline at an explicit date."""
    at = parse_ts(commands.require(args, "at"), "at")
    rows = []
    # Deadline comparison bounds the scan in SQL; the exact check
    # below still decides for the boundary second.
    candidates = ctx.store.list_compared(
        "lost_items",
        "claim_deadline",
        "<=",
        format_ts(at),
        where={"status": "stored"},
        order="found_at",
    )
    for item in candidates:
        if parse_ts(str(item["claim_deadline"])) < at:
            item["disposal_route"] = DISPOSAL_ROUTE[str(item["category"])]
            rows.append(item)
    return rows
