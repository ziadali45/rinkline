"""One runner for the per-slice CLI full-surface tests.

Every slice's ``test_cli_full_surface`` copied the same mechanics:
build a context per role, call handlers with string arguments
threading earlier result ids in, and assert fields or lengths of
the results. Those mechanics live here once; a slice test now only
states its own steps -- ``manager(handler, args, save=..., checks=...)``
and its ``operator``/``viewer`` twins -- so the surface each slice
exercises stays explicit without the copied body around it.

Argument values are strings, or ``ref("plot")`` for
``str(saved["plot"]["id"])`` (``ref(name, field)`` for another
field of a saved result). A check is ``(path, expected)``: ``""``
is the whole result, ``"len"`` its length, ``"contains:genres"``
membership in that field, ``"is:eligible"`` identity, and
``"list:code"`` the field of every row; any other path is a dotted
field/index path such as ``"status"`` or ``"0.points_bp"``. All
checks compare for equality unless the prefix says otherwise.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rinkline.commands import Context

Ctx = Callable[[str], Context]
Handler = Callable[[Context, Mapping[str, str]], Any]
Check = tuple[str, Any]


@dataclass(frozen=True)
class Ref:
    """Placeholder for a saved result's field, as a string argument."""

    name: str
    field: str = "id"


def ref(name: str, field: str = "id") -> Ref:
    return Ref(name, field)


ArgValue = str | Ref


@dataclass(frozen=True)
class Step:
    role: str
    handler: Handler
    args: Mapping[str, ArgValue]
    save: str | None = None
    checks: tuple[Check, ...] = ()


class _Role:
    """Step factory for one role: ``manager(handler, args, ...)``."""

    def __init__(self, role: str) -> None:
        self.role = role

    def __call__(
        self,
        handler: Handler,
        args: Mapping[str, ArgValue],
        *,
        save: str | None = None,
        checks: tuple[Check, ...] = (),
    ) -> Step:
        return Step(self.role, handler, args, save, checks)


manager = _Role("manager")
operator = _Role("operator")
viewer = _Role("viewer")


def _resolve(result: Any, path: str) -> Any:
    value = result
    for part in path.split("."):
        value = value[int(part)] if part.isdigit() else value[part]
    return value


def _check(label: str, step: Step, result: Any, path: str, expected: Any) -> None:
    name = getattr(step.handler, "__name__", "handler")
    if path == "":
        actual, ok = result, result == expected
    elif path == "len":
        actual, ok = len(result), len(result) == expected
    elif path.startswith("contains:"):
        actual = _resolve(result, path.removeprefix("contains:"))
        ok = expected in actual
    elif path.startswith("is:"):
        actual = _resolve(result, path.removeprefix("is:"))
        ok = actual is expected
    elif path.startswith("list:"):
        field = path.removeprefix("list:")
        actual = [row[field] for row in result]
        ok = actual == expected
    else:
        actual = _resolve(result, path)
        ok = actual == expected
    assert ok, f"{label} {name} check {path!r}: {actual!r} != {expected!r}"


def run_cli_surface(ctx_factory: Ctx, label: str, steps: Sequence[Step]) -> dict[str, Any]:
    """Run ``steps`` in order, threading saved ids and checking results.

    ``label`` names the slice in check failures.
    """
    contexts: dict[str, Context] = {}
    saved: dict[str, Any] = {}
    for step in steps:
        if step.role not in contexts:
            contexts[step.role] = ctx_factory(step.role)
        args = {
            key: str(saved[value.name][value.field]) if isinstance(value, Ref) else value
            for key, value in step.args.items()
        }
        result = step.handler(contexts[step.role], args)
        if step.save is not None:
            saved[step.save] = result
        for path, expected in step.checks:
            _check(label, step, result, path, expected)
    return saved
