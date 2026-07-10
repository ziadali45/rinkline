"""Field and spec declarations, factories, coercion, helpers.

Split from ``store_spec`` so the declarative shapes (Field,
Spec, the recurring field factories, and value coercion) and
the shared validator and league-report helpers slices call
read in one place; ``store_spec`` re-exports every name
here, and ``store`` re-exports them again, so slices keep
importing from either place.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from rinkline.dates import normalise_ts
from rinkline.errors import ValidationError

if TYPE_CHECKING:
    from rinkline.store import Store

Record = dict[str, Any]
Hook = Callable[["Store", Record], None]
TransitionHook = Callable[["Store", Record, str], None]


_KINDS = ("text", "int", "float", "bool", "ts")
# The one SQL-identifier shape every layer whitelists against:
# db.quote_identifier, migration table rendering, and spec field
# names all import this instead of re-declaring the pattern.
IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _check_identifier(name: str, what: str) -> None:
    if not IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"{what} name {name!r} is not a safe SQL identifier")


@dataclass(frozen=True)
class Field:
    name: str = ""
    kind: str = "text"
    required: bool = True
    default: Any = None
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None
    pattern: str | None = None
    immutable: bool = False

    def __post_init__(self) -> None:
        # An empty name is a placeholder that ``spec()`` fills from
        # the keyword the field was declared under; a Spec refuses
        # placeholders, so one can never reach SQL unnamed.
        if self.name:
            _check_identifier(self.name, "field")
        if self.kind not in _KINDS:
            raise ValueError(f"unknown field kind {self.kind!r}")


@dataclass(frozen=True)
class Spec:
    """Declarative shape of one table plus its lifecycle."""

    table: str
    fields: tuple[Field, ...]
    unique: tuple[str, ...] = ()
    # Inferred when omitted: a field named "status" is the lifecycle
    # field, statuses missing from ``transitions`` are final, and a
    # ``validate`` hook guards both create and update. Slices declare
    # only what differs from those defaults.
    status_field: str | None = None
    transitions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    validate: Hook | None = None
    before_create: Hook | None = None
    before_update: Hook | None = None
    before_transition: TransitionHook | None = None

    def __post_init__(self) -> None:
        _check_identifier(self.table, "table")
        if any(not item.name for item in self.fields):
            raise ValueError(f"table {self.table} declares an unnamed field")
        names = [item.name for item in self.fields]
        if len(names) != len(set(names)):
            raise ValueError(f"table {self.table} declares a field twice")
        for column in self.unique:
            if column not in names:
                raise ValueError(f"table {self.table} unique column {column!r} is not a field")
        if self.status_field is None and "status" in names:
            object.__setattr__(self, "status_field", "status")
        if self.status_field is not None:
            choices = self.field_map[self.status_field].choices
            filled = {state: tuple(self.transitions.get(state, ())) for state in choices}
            object.__setattr__(self, "transitions", filled)
        if self.validate is not None:
            if self.before_create is None:
                object.__setattr__(self, "before_create", self.validate)
            if self.before_update is None:
                object.__setattr__(self, "before_update", self.validate)

    @property
    def field_map(self) -> dict[str, Field]:
        return {item.name: item for item in self.fields}

    @property
    def columns(self) -> list[str]:
        return ["id", *[item.name for item in self.fields], "created_at", "updated_at"]


# Field factories: the recurring shapes, declared once. Money is always
# integer cents, references are immutable foreign keys, stamps are UTC.
def text(
    name: str = "",
    max_length: int = 80,
    *,
    required: bool = True,
    default: Any = None,
    choices: tuple[str, ...] = (),
    pattern: str | None = None,
) -> Field:
    return Field(
        name,
        required=required,
        default=default,
        choices=choices,
        max_length=max_length,
        pattern=pattern,
    )


def ref(name: str = "", *, required: bool = True) -> Field:
    return Field(name, "int", required=required, immutable=True)


def money(
    name: str = "",
    *,
    default: int | None = None,
    maximum: int = 10_000_000,
    required: bool | None = None,
) -> Field:
    return Field(
        name,
        "int",
        required=default is None if required is None else required,
        default=default,
        minimum=0,
        maximum=maximum,
    )


def count(
    name: str = "",
    *,
    minimum: int = 0,
    maximum: int = 100_000,
    default: int | None = None,
    required: bool | None = None,
) -> Field:
    return Field(
        name,
        "int",
        required=default is None if required is None else required,
        default=default,
        minimum=minimum,
        maximum=maximum,
    )


def stamp(name: str = "", *, required: bool = True) -> Field:
    return Field(name, "ts", required=required)


def status(default: str, choices: tuple[str, ...]) -> Field:
    return Field("status", default=default, choices=choices)


EMAIL_PATTERN = r"[^@\s]+@[^@\s]+\.[^@\s]+"

# The in-service lifecycle shared by equipment-like slices: a failed
# check sidelines the unit, a passing one returns it, retirement is
# final from either state. Declared once so slices stop copying it.
SERVICE_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "in_service": ("out_of_service", "retired"),
    "out_of_service": ("in_service", "retired"),
}


def email(name: str = "contact_email", *, required: bool = True) -> Field:
    """A contact email: one pattern, declared once for every slice."""
    return Field(name, required=required, max_length=120, pattern=EMAIL_PATTERN)


def flag(name: str = "") -> Field:
    return Field(name, "bool", default=0)


def spec(
    table: str,
    *,
    unique: tuple[str, ...] = (),
    status_field: str | None = None,
    transitions: Mapping[str, tuple[str, ...]] | None = None,
    validate: Hook | None = None,
    before_create: Hook | None = None,
    before_update: Hook | None = None,
    before_transition: TransitionHook | None = None,
    **fields: Field,
) -> Spec:
    """Declare a table with each field named once, as a keyword.

    ``code=text(max_length=20)`` replaces ``text("code", ...)``:
    the column name is the keyword, so it cannot be spelled two
    ways in one declaration, and renaming a column is one edit
    that every reference checker can follow. Field order is the
    declaration order, which is the migration column order the
    store pins at startup. A field that carries a different
    explicit name is refused rather than silently renamed; the
    ``email()`` factory's conventional default is the one
    placeholder allowed to yield to the keyword.
    """
    named: list[Field] = []
    for name, declared in fields.items():
        if declared.name not in ("", "contact_email", name):
            raise ValueError(f"field declared as {name!r} but named {declared.name!r} in {table}")
        named.append(replace(declared, name=name))
    return Spec(
        table=table,
        fields=tuple(named),
        unique=unique,
        status_field=status_field,
        transitions=transitions or {},
        validate=validate,
        before_create=before_create,
        before_update=before_update,
        before_transition=before_transition,
    )


def recorded_spec(
    table: str,
    *,
    unique: tuple[str, ...] = (),
    validate: Hook | None = None,
    **fields: Field,
) -> Spec:
    """An append-only event table: recorded once, voidable, never edited.

    Readings, checks, deliveries, and payments across the rink share
    exactly this lifecycle — a row is ``recorded`` and the only move
    is to ``void`` so a mistaken entry leaves an audit trail instead
    of vanishing. Declaring that pair per slice invited drift (one
    slice voiding from a state another forbade); here it is stated
    once and every event table inherits the same refusal. The status
    field is appended last, matching the migration column order the
    slices already ship, and a caller that also declares ``status``
    is refused rather than silently overriding the lifecycle.
    """
    if "status" in fields:
        raise ValueError(f"recorded table {table} must not declare its own status")
    declared: dict[str, Field] = {**fields, "status": status("recorded", ("recorded", "void"))}
    named: list[Field] = []
    for name, declared_field in declared.items():
        if declared_field.name not in ("", "contact_email", name):
            raise ValueError(
                f"field declared as {name!r} but named {declared_field.name!r} in {table}"
            )
        named.append(replace(declared_field, name=name))
    return Spec(
        table=table,
        fields=tuple(named),
        unique=unique,
        transitions={"recorded": ("void",)},
        validate=validate,
    )


def specs_of(*declared: Spec) -> dict[str, Spec]:
    """Index a slice's specs by table, refusing a table claimed twice.

    Every slice ends with the same dict comprehension; the one place
    it lives now also checks the mistake that comprehension hid —
    listing one spec twice, or two specs for one table, which used
    to drop a table from the registry without a word.
    """
    indexed: dict[str, Spec] = {}
    for item in declared:
        if item.table in indexed:
            raise ValueError(f"table {item.table!r} is declared twice in one slice")
        indexed[item.table] = item
    return indexed


def _coerce(spec_field: Field, value: Any) -> Any:
    name, kind = spec_field.name, spec_field.kind
    if value is None:
        if spec_field.required:
            raise ValidationError(f"{name} is required")
        return None
    try:
        if kind == "int":
            if isinstance(value, bool):
                raise ValueError
            coerced: Any = int(value)
            if isinstance(value, float) and value != coerced:
                raise ValueError
        elif kind == "float":
            if isinstance(value, bool):
                raise ValueError
            coerced = float(value)
        elif kind == "bool":
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in ("true", "yes", "1"):
                    coerced = 1
                elif lowered in ("false", "no", "0"):
                    coerced = 0
                else:
                    raise ValueError
            else:
                coerced = 1 if value else 0
        elif kind == "ts":
            coerced = normalise_ts(str(value), name)
        else:
            coerced = str(value).strip()
            if spec_field.required and not coerced:
                raise ValidationError(f"{name} must not be blank")
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be a valid {kind}: {value!r}") from None
    if spec_field.choices and coerced not in spec_field.choices:
        allowed = ", ".join(spec_field.choices)
        raise ValidationError(f"{name} must be one of {allowed}: {coerced!r}")
    if isinstance(coerced, (int, float)) and not isinstance(coerced, bool):
        if spec_field.minimum is not None and coerced < spec_field.minimum:
            raise ValidationError(f"{name} must be >= {spec_field.minimum:g}")
        if spec_field.maximum is not None and coerced > spec_field.maximum:
            raise ValidationError(f"{name} must be <= {spec_field.maximum:g}")
    if isinstance(coerced, str):
        if spec_field.max_length is not None and len(coerced) > spec_field.max_length:
            raise ValidationError(f"{name} exceeds {spec_field.max_length} characters")
        # An optional patterned field may be left blank; a supplied
        # value must still match the pattern exactly.
        if spec_field.pattern and coerced and not re.fullmatch(spec_field.pattern, coerced):
            raise ValidationError(f"{name} has an invalid format: {coerced!r}")
    return coerced


def _spec_from_fields(
    table: str,
    fields: dict[str, Field],
    *,
    unique: tuple[str, ...] = (),
    transitions: Mapping[str, tuple[str, ...]] | None = None,
    validate: Hook | None = None,
) -> Spec:
    """Build a Spec from a fields dict, naming each field by its key."""
    named = [replace(declared, name=name) for name, declared in fields.items()]
    return Spec(
        table=table,
        fields=tuple(named),
        unique=unique,
        transitions=transitions or {},
        validate=validate,
    )


def team_spec(table: str) -> Spec:
    """A club team register: code, name, captain, lifecycle."""
    fields: dict[str, Field] = {
        "code": text(max_length=20),
        "name": text(max_length=80),
        "captain_name": text(max_length=80),
        "status": status("active", ("active", "suspended", "retired")),
    }
    return _spec_from_fields(table, fields, unique=("code",), transitions=SERVICE_TRANSITIONS)


def player_spec(
    table: str, positions: tuple[str, ...], counters: tuple[str, ...] = ("goals",)
) -> Spec:
    """A club player register: identity, team, position, counters."""
    fields: dict[str, Field] = {
        "code": text(max_length=20),
        "name": text(max_length=80),
        "email": email(),
        "team_id": ref(),
        "position": text(choices=positions),
    }
    for counter in counters:
        fields[counter] = count(minimum=0, maximum=100_000, default=0)
    fields["status"] = status("active", ("active", "suspended", "retired"))
    return _spec_from_fields(
        table,
        fields,
        unique=("code", "email"),
        transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    )


def match_spec(
    table: str,
    venue_key: str,
    validate: Hook,
    score_counts: tuple[tuple[str, int], ...],
    member_kinds: tuple[str, ...],
    extra: dict[str, Field] | None = None,
) -> Spec:
    """A club fixture: venue, two teams, fee, score, league points."""
    fields: dict[str, Field] = {
        venue_key: ref(),
        "home_team_id": ref(),
        "away_team_id": ref(),
    }
    fields.update(extra or {})
    fields.update(
        fee_cents=money(),
        refund_cents=money(default=0),
        member_kind=text(choices=member_kinds),
        starts_at=stamp(),
    )
    for name, maximum in score_counts:
        fields[name] = count(minimum=0, maximum=maximum, default=0)
    fields["home_league_points"] = count(minimum=0, maximum=10, default=0)
    fields["away_league_points"] = count(minimum=0, maximum=10, default=0)
    fields["status"] = status("scheduled", ("scheduled", "playing", "finished", "cancelled"))
    return _spec_from_fields(
        table,
        fields,
        transitions={
            "scheduled": ("playing", "cancelled"),
            "playing": ("finished", "cancelled"),
        },
        validate=validate,
    )
