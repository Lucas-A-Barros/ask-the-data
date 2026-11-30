"""What happened on the last data load: one report for every source.

The spreadsheet loader, the month trackers and the database extracts all
write into the same LoadReport, so the toolbox can turn any problem into a
caveat on exactly the answers it affects.
"""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class LoadReport:
    loaded_at: datetime
    rows: dict[str, int] = field(default_factory=dict)  # table -> rows loaded
    bad_cells: dict[str, dict[str, int]] = field(default_factory=dict)  # table -> column -> cells that became NULL
    reconciliation: dict[str, list[str]] = field(default_factory=dict)  # metric -> differences found (only if any)
    error: str | None = None  # set when the main load failed; the previous tables stay in place
    table_errors: dict[str, str] = field(default_factory=dict)  # table -> why it was not refreshed
    loading: bool = False  # true until the first load has finished: no tables to read yet
