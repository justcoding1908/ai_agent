"""T3 show working + test oracles. The known answers live ONLY in tests/ (never in engine/).
They were recomputed from the raw CSVs and match the signed acceptance certificate.
"""
from pathlib import Path

import pytest

from engine.calc import Calculator

LIB = Path(__file__).resolve().parent.parent / "library"
pytestmark = pytest.mark.skipif(not LIB.exists(), reason="project library not present")

W = "camsys_weekly_zone_metrics.csv"
PILOT_BASE = {"camera_cohort": "pilot", "week_start": {"between": ["2026-05-11", "2026-05-18"]}}   # pilot weeks 1-2
PILOT_LAST4 = {"camera_cohort": "pilot", "week_start": {"between": ["2026-06-08", "2026-06-29"]}}  # last 4 pilot weeks
PILOT_LAST2 = {"camera_cohort": "pilot", "week_start": {"between": ["2026-06-22", "2026-06-29"]}}
SEP4 = {"week_start": {"between": ["2026-08-31", "2026-09-21"]}}


@pytest.fixture(scope="module")
def calc(tmp_path_factory):
    return Calculator(LIB, tmp_path_factory.mktemp("run"))


def test_k1_ppe_baseline_and_final(calc):
    base = calc.ratio_sum("C-K1-base", W, "ppe_compliant", "persons_observed", PILOT_BASE)
    final = calc.ratio_sum("C-K1-final", W, "ppe_compliant", "persons_observed", PILOT_LAST4)
    assert base["display"] == "68.9%" and final["display"] == "91.1%"
    assert final["rows_used"] == 16  # 4 weeks x 4 zones, pilot cohort
    assert "sum(ppe_compliant)" in final["derivation"] and final["row_lines"]  # working is shown


def test_k2_zone_breaches(calc):
    base = calc.rate_per_1000("C-K2-base", W, "restricted_zone_breaches", "camera_hours", PILOT_BASE)
    final = calc.rate_per_1000("C-K2-final", W, "restricted_zone_breaches", "camera_hours", PILOT_LAST4)
    assert (base["display"], final["display"]) == ("5.58 per 1,000", "3.00 per 1,000")
    assert calc.pct_change("C-K2-chg", "C-K2-base", "C-K2-final")["display"] == "-46%"
    sep = calc.rate_per_1000("C-K2-sep", W, "restricted_zone_breaches", "camera_hours", {"camera_cohort": "pilot", **SEP4})
    assert sep["display"] == "1.26 per 1,000"
    assert calc.pct_change("C-K2-sep-chg", "C-K2-base", "C-K2-sep")["display"] == "-77%"


def test_k4_false_alarms(calc):
    assert calc.ratio_sum("C-K4", W, "alerts_false_verified", "alerts_raised", PILOT_LAST2)["display"] == "9.7%"


def test_september_ppe_by_cohort_never_blended_alone(calc):
    pilot = calc.ratio_sum("C-S-pilot", W, "ppe_compliant", "persons_observed", {"camera_cohort": "pilot", **SEP4})
    scale = calc.ratio_sum("C-S-scale", W, "ppe_compliant", "persons_observed", {"camera_cohort": "scale", **SEP4})
    allc = calc.ratio_sum("C-S-all", W, "ppe_compliant", "persons_observed", SEP4)
    assert (pilot["display"], scale["display"], allc["display"]) == ("94.4%", "87.2%", "89.2%")


def test_k3_cannot_be_reproduced_from_weekly_medians(calc):
    """Weekly zone medians do not give the certificate's 4.9 min: the engine must cite the certificate and flag the method."""
    mean = calc.mean_window("C-K3-try", W, "median_ack_minutes", PILOT_LAST4)
    assert mean["display"] != "4.9"
    calc.median_window("C-K3-try2", W, "median_ack_minutes", PILOT_LAST4)
    assert calc.get("C-K3-try2")["notes"]


def test_manual_walk_vs_camera_week1_are_different_methods(calc):
    walk = calc.ratio_sum("C-walk", "baseline_manual_safety_walks_2025Q4.csv", "fully_compliant", "people_observed")
    wk1 = calc.ratio_sum("C-cam-wk1", W, "ppe_compliant", "persons_observed", {"camera_cohort": "pilot", "week_start": "2026-05-11"})
    assert (walk["display"], wk1["display"]) == ("73.8%", "63.4%")
    assert walk["rows_used"] and calc.get("C-walk")["inputs"]["sum_people_observed"] == 882


def test_gate_turnaround_anpr_only(calc):
    g = "gate_truck_turnaround_daily.csv"
    anpr = {"source": {"contains": "ANPR"}}
    a = calc.mean_window("C-G-a", g, "avg_turnaround_min", {**anpr, "date": {"between": ["2026-08-03", "2026-08-17"]}})
    b = calc.mean_window("C-G-b", g, "avg_turnaround_min", {**anpr, "date": {"between": ["2026-08-18", "2026-08-24"]}})
    c = calc.mean_window("C-G-c", g, "avg_turnaround_min", {**anpr, "date": {"between": ["2026-08-25", "2026-09-30"]}})
    assert (round(a["result"], 1), round(b["result"], 1), round(c["result"], 1)) == (88.5, 82.8, 67.6)
