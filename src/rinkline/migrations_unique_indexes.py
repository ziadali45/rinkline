"""Unique-index migration (315), append-only.

Every spec-declared unique column already carried a database
UNIQUE constraint except ``wristband_stock.colour`` and
``wristband_stock.kind``, where uniqueness was only the store's
check-then-act pre-check: two concurrent writers could both pass
the check and both insert. These indexes make the database the
arbiter for those two columns too, matching the semantics the
store already enforced (each column unique on its own), so no
row the application could have written violates them. Never edit
a shipped entry; add the next version.
"""

from __future__ import annotations

UNIQUE_INDEX_ROWS: tuple[tuple[int, str, str], ...] = (
    (
        315,
        "wristband_stock_unique_indexes",
        """
        CREATE UNIQUE INDEX uq_wristband_stock_colour
            ON wristband_stock (colour);
        CREATE UNIQUE INDEX uq_wristband_stock_kind
            ON wristband_stock (kind);
        """,
    ),
)
