"""Helpers for the golden-set evals: read the cases, find the number, compare it."""

from pathlib import Path

import yaml

REQUIRED = ("id", "question", "metric", "args", "pick", "expected", "tolerance_pct", "note")


def load_cases(path: Path) -> list[dict]:
    """Read golden.yaml. A case missing a field, or a repeated id, fails loudly."""
    with open(path, encoding="utf-8") as f:
        cases = yaml.safe_load(f)["cases"]  # safe_load turns 2026-10-01 into a date
    seen = set()
    for case in cases:
        missing = [field for field in REQUIRED if field not in case]
        if missing:
            raise ValueError(f"Golden case {case.get('id', '?')} is missing {missing}.")
        if case["id"] in seen:
            raise ValueError(f"Golden case id {case['id']} is a duplicate.")
        seen.add(case["id"])
    return cases


def pick_number(rows: list[dict], pick: dict) -> float:
    """Find the number a case checks inside a metric's rows (see the pick forms in golden.yaml)."""
    if pick.get("count_rows"):
        return len(rows)
    if "match" in pick:
        for row in rows:
            if all(row.get(key) == value for key, value in pick["match"].items()):
                return float(row[pick["field"]])
        raise ValueError(f"no row matches {pick['match']}")
    if not rows:
        raise ValueError("the metric returned no rows")
    return float(rows[0][pick["field"]])


def within(actual: float, expected: float, tolerance_pct: float) -> bool:
    return abs(actual - expected) <= abs(expected) * tolerance_pct / 100
