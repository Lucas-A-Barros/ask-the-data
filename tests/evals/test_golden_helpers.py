from datetime import date

import pytest

from evals.golden import load_cases, pick_number, within

REVENUE_ROWS = [{"service": "contingency", "value": 1000.0}, {"service": "total", "value": 1250.0}]


def test_pick_a_field_of_the_matching_row():
    assert pick_number(REVENUE_ROWS, {"match": {"service": "total"}, "field": "value"}) == 1250


def test_pick_a_field_of_the_first_row():
    assert pick_number([{"value": 7}], {"field": "value"}) == 7


def test_pick_counts_rows():
    assert pick_number([{"client": "A"}, {"client": "B"}], {"count_rows": True}) == 2
    assert pick_number([], {"count_rows": True}) == 0


def test_pick_fails_when_no_row_matches():
    with pytest.raises(ValueError, match="no row matches"):
        pick_number(REVENUE_ROWS, {"match": {"service": "rpo"}, "field": "value"})


def test_counts_must_match_exactly():
    assert within(3, 3, 0)
    assert not within(4, 3, 0)


def test_dollars_may_differ_by_the_tolerance():
    assert within(101.9, 100, 2)
    assert not within(102.1, 100, 2)
    assert within(0, 0, 2)


def test_cases_load_with_real_dates_and_unique_ids(tmp_path):
    path = tmp_path / "golden.yaml"
    path.write_text(
        "cases:\n"
        "  - {id: a, question: q, metric: revenue, args: {start: 2026-10-01}, pick: {field: value},"
        " expected: 1, tolerance_pct: 0, note: n}\n", encoding="utf-8")
    cases = load_cases(path)
    assert cases[0]["args"]["start"] == date(2026, 10, 1)


def test_duplicate_ids_are_refused(tmp_path):
    path = tmp_path / "golden.yaml"
    case = ("  - {id: a, question: q, metric: m, args: {}, pick: {field: value},"
            " expected: 1, tolerance_pct: 0, note: n}\n")
    path.write_text("cases:\n" + case + case, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(path)
