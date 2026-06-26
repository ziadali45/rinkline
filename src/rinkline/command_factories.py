"""Handler factories, re-exported from ``command_delegates``.

The factories live in ``command_delegates``; this module keeps
the import surface ``commands`` already uses.
"""

from __future__ import annotations

from rinkline.command_delegates import LIST_PAGE_DEFAULT as LIST_PAGE_DEFAULT
from rinkline.command_delegates import LIST_PAGE_MAX as LIST_PAGE_MAX
from rinkline.command_delegates import calculator as calculator
from rinkline.command_delegates import creator as creator
from rinkline.command_delegates import dated_transitioner as dated_transitioner
from rinkline.command_delegates import delegate as delegate
from rinkline.command_delegates import lister as lister
from rinkline.command_delegates import page_limit as page_limit
from rinkline.command_delegates import shower as shower
from rinkline.command_delegates import stamp_updater as stamp_updater
from rinkline.command_delegates import transitioner as transitioner
