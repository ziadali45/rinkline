"""Duplication gate: ceilings 12.0% duplicated lines / block repeat 5.

A line counts as duplicated when it belongs to a normalised block of
``BLOCK`` consecutive meaningful lines that appears more than once
across ``src/`` and ``tests/``. Blank lines, comments, and imports are
ignored. The second number is the largest number of times any single
block repeats. Both must stay at or under their ceilings; the gate
exists so shared logic gets factored instead of copied per slice.
Raising a ceiling to make this pass is forbidden: factor the code.

Run directly (``python scripts/duplication.py``) or in CI. With
``--worst N`` it also prints the most repeated blocks and where they
live, which is where the next refactor should start.
"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

CEILING_PERCENT = 12.0
CEILING_BLOCK_REPEATS = 5
BLOCK = 4
ROOT = Path(__file__).resolve().parent.parent

Block = tuple[str, ...]
Sites = dict[Block, list[tuple[Path, int]]]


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


def _scan(root: Path) -> tuple[Counter[Block], Sites, int]:
    files = sorted((root / "src").rglob("*.py")) + sorted((root / "tests").rglob("*.py"))
    block_counts: Counter[Block] = Counter()
    block_sites: Sites = defaultdict(list)
    total = 0
    for path in files:
        lines = meaningful_lines(path)
        total += len(lines)
        for start in range(len(lines) - BLOCK + 1):
            block = tuple(lines[start : start + BLOCK])
            block_counts[block] += 1
            block_sites[block].append((path, start))
    return block_counts, block_sites, total


def measure(root: Path = ROOT) -> tuple[float, int, int]:
    """Return (duplicated percent, max block repeats, total lines)."""
    block_counts, block_sites, total = _scan(root)
    duplicated: set[tuple[Path, int]] = set()
    for block, count in block_counts.items():
        if count < 2:
            continue
        for path, start in block_sites[block]:
            duplicated.update((path, start + offset) for offset in range(BLOCK))
    percent = 100.0 * len(duplicated) / total if total else 0.0
    return percent, max(block_counts.values(), default=0), total


def worst_blocks(root: Path = ROOT, limit: int = 5) -> list[tuple[Block, list[str]]]:
    """The most repeated blocks, with ``path:line`` sites for each."""
    block_counts, block_sites, _total = _scan(root)
    ranked = sorted(
        ((block, n) for block, n in block_counts.items() if n >= 2),
        key=lambda item: (-item[1], item[0]),
    )[:limit]
    return [
        (block, [f"{path.relative_to(root)}:{start + 1}" for path, start in block_sites[block]])
        for block, _n in ranked
    ]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    percent, max_repeats, total = measure()
    print(
        f"duplication: {percent:.2f}% of {total} lines in repeated {BLOCK}-line blocks; "
        f"max block repeats {max_repeats} (ceilings {CEILING_PERCENT}% / {CEILING_BLOCK_REPEATS})"
    )
    if "--worst" in args:
        for block, sites in worst_blocks():
            print(f"  x{len(sites)} at {', '.join(sites)}")
            for line in block:
                print(f"      {line}")
    if percent > CEILING_PERCENT or max_repeats > CEILING_BLOCK_REPEATS:
        print("duplication gate FAILED", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
