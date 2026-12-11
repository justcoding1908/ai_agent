"""calc.py on a synthetic table: filters, pooled ratios, logging, and refusals. No project data."""
import json

import pytest

from engine.calc import CalcError, Calculator

CSV = """week,grp,good,total,hours,minutes
2026-01-05,a,50,100,10,5.0
2026-01-12,a,60,100,10,4.0
2026-01-19,a,90,100,10,3.0
2026-01-19,b,10,300,10,9.0
"""


@pytest.fixture
def calc(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "t.csv").write_text(CSV, encoding="utf-8")
    return Calculator(lib, tmp_path / "run")


def test_ratio_is_pooled_not_average_of_ratios(calc):
    e = calc.ratio_sum("C-2", "t.csv", "good", "total")
    assert e["result"] == pytest.approx(210 / 600 * 100)  # 35.0; an average of row ratios would give ~50.8
    assert e["rows_used"] == 4 and e["row_lines"] == [2, 3, 4, 5]


def test_filter_between_and_list(calc):
    e = calc.rate_per_1000("C-3", "t.csv", "good", "hours", where={"week": {"between": ["2026-01-12", "2026-01-19"]}, "grp": ["a"]})
    assert e["rows_used"] == 2 and e["result"] == pytest.approx(150 / 20 * 1000)


def test_every_call_is_logged_with_working(calc, tmp_path):
    calc.ratio_sum("C-1", "t.csv", "good", "total", where={"grp": "a"})
    log = json.loads((tmp_path / "run" / "calc_log.json").read_text(encoding="utf-8"))
    e = log[0]
    assert e["fn"] == "ratio_sum" and e["filter"] == {"grp": "a"} and e["rows_used"] == 3
    assert e["inputs"] == {"sum_good": 200.0, "sum_total": 300.0} and "200.00 / 300.00" in e["derivation"]


def test_pct_change_uses_earlier_results_and_cited_facts(calc):
    calc.ratio_sum("C-old", "t.csv", "good", "total", where={"week": "2026-01-05"})
    calc.ratio_sum("C-new", "t.csv", "good", "total", where={"week": "2026-01-19", "grp": "a"})
    assert calc.pct_change("C-chg", "C-old", "C-new")["result"] == pytest.approx(80.0)
    assert calc.difference("C-d", {"value": 12.4, "fact_id": "F-1"}, {"value": 3.9, "fact_id": "F-2"})["result"] == pytest.approx(8.5)


def test_bare_numbers_and_unknown_functions_are_refused(calc):
    with pytest.raises(CalcError):
        calc.difference("C-x", 12.4, 3.9)  # no fact_id: untraceable
    with pytest.raises(CalcError):
        calc.call("eval", "C-y")
    with pytest.raises(CalcError):
        calc.ratio_sum("C-z", "t.csv", "good", "total", where={"grp": "nope"})  # selects nothing
    with pytest.raises(CalcError):
        calc.ratio_sum("C-w", "../../etc/passwd", "good", "total")


def test_same_id_same_args_is_idempotent_but_conflict_is_an_error(calc):
    calc.ratio_sum("C-1", "t.csv", "good", "total")
    assert calc.ratio_sum("C-1", "t.csv", "good", "total")["rows_used"] == 4
    with pytest.raises(CalcError):
        calc.ratio_sum("C-1", "t.csv", "good", "total", where={"grp": "a"})


def test_business_days_skips_weekends_and_holidays(calc):
    # Mon 2026-03-02 + 10 business days = Mon 2026-03-16
    assert calc.business_days("C-b", "2026-03-02", 10)["display"] == "2026-03-16"
    assert calc.business_days("C-b2", "2026-03-02", 10, holidays=["2026-03-04"])["display"] == "2026-03-17"
