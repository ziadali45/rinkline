"""Duplication gate: ceilings 16.0% duplicated lines / block repeat 5.

A line counts as duplicated when it belongs to a normalised block of
``BLOCK`` consecutive meaningful lines that appears more than once
across ``src/`` and ``tests/``. Blank lines, comments, and imports are
ignored. The second number is the largest number of times any single
block repeats. Both must stay at or under their ceilings; the gate
exists so shared logic gets factored instead of copied per slice.
"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

CEILING_PERCENT = 16.0
CEILING_BLOCK_REPEATS = 5
BLOCK = 4
ROOT = Path(__file__).resolve().parent.parent


def meaningful_lines(path: Path) -> list[str]:
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "import ", "from ")):
            continue
        if not any(char.isalnum() for char in stripped):
            continue  # punctuation-only lines carry no logic to duplicate
        lines.append(" ".join(stripped.split()))
    return lines


def measure(root: Path = ROOT) -> tuple[float, int, int]:
    """Return (duplicated percent, max block repeats, total lines)."""
    files = sorted((root / "src").rglob("*.py")) + sorted((root / "tests").rglob("*.py"))
    per_file = {path: meaningful_lines(path) for path in files}
    block_counts: Counter[tuple[str, ...]] = Counter()
    block_sites: dict[tuple[str, ...], list[tuple[Path, int]]] = defaultdict(list)
    total = 0
    for path, lines in per_file.items():
        total += len(lines)
        for start in range(len(lines) - BLOCK + 1):
            block = tuple(lines[start : start + BLOCK])
            block_counts[block] += 1
            block_sites[block].append((path, start))
    duplicated: set[tuple[Path, int]] = set()
    for block, count in block_counts.items():
        if count < 2:
            continue
        for path, start in block_sites[block]:
            duplicated.update((path, start + offset) for offset in range(BLOCK))
    percent = 100.0 * len(duplicated) / total if total else 0.0
    max_repeats = max(block_counts.values(), default=0)
    return percent, max_repeats, total


def main() -> int:
    percent, max_repeats, total = measure()
    print(
        f"duplication: {percent:.2f}% of {total} lines in repeated {BLOCK}-line blocks; "
        f"max block repeats {max_repeats} (ceilings {CEILING_PERCENT}% / {CEILING_BLOCK_REPEATS})"
    )
    if percent > CEILING_PERCENT or max_repeats > CEILING_BLOCK_REPEATS:
        print("duplication gate FAILED", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
