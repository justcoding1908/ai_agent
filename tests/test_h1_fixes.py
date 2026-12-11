"""Fixes from the H1 rejection: method-change guard, context-only cards, target rule, signed headline, code-built survey card.
All offline (stubs); the survey test on the real library reads only the CSV and runs the calculator."""
import json
from pathlib import Path

import pytest

from engine import methods, verify
from engine.agents import metrics, writer
from engine.calc import Calculator
from engine.runio import write_json
from engine.schemas import CalcRequest, MetricsOutput, Measurement, ResultCard

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "library"


def fact(i, claim, quote=None, numbers=(), source_type="email_thread", chunk="CH-1", file="f.md", status="current"):
    nums = [{"v": n[0], "unit": n[1], "label": n[2]} if isinstance(n, tuple) else {"v": n, "unit": "", "label": ""} for n in numbers]
    return {"fact_id": i, "file": file, "loc": "line 1", "quote": quote or claim, "claim": claim, "type": "result", "date": None, "actor": None,
            "chunk_id": chunk, "source_type": source_type, "source_rank": 3, "status": status, "superseded_by": None, "numbers": nums,
            "entities": [], "assumption": False, "verified_by": "quote_match"}


def card(**kw):
    base = dict(kpi_id="K9", title="Release lead time", definition="x", definition_fact_ids=[], target_text=None, target_fact_ids=[], measurements=[],
                derived=[], status="n/a", status_fact_ids=[], contributors=[], conflict_ids=[], claim_status="usable", caveat=None,
                refusal_reason=None, assumption=False, definition_changed=False, definition_change_fact_ids=[])
    return ResultCard(**{**base, **kw})


def calc_m(role, cid, file, col, where, label="m", window="w", unit="", decimals=1):
    args = {"file": file, "col": col, "where": where, "unit": unit, "decimals": decimals}
    return Measurement(role=role, label=label, window_text=window, method_text="mean", calc=CalcRequest(fn="mean_window", calc_id=cid, args_json=json.dumps(args)),
                       cited_fact_id=None, cited_value=None, cited_unit=None)


@pytest.fixture
def lib(tmp_path):
    d = tmp_path / "lib"
    d.mkdir()
    (d / "gate.csv").write_text("date,source,value\n2026-01-05,register,100\n2026-01-12,register,90\n2026-02-02,auto,70\n2026-02-09,auto,60\n2026-02-16,auto,50\n", encoding="utf-8")
    (d / "seg.csv").write_text("week,cohort,value\n2026-01-05,old,50\n2026-01-05,new,40\n2026-01-12,old,60\n2026-01-12,new,45\n", encoding="utf-8")
    return d


def build(lib, tmp_path, cards, facts, **kw):
    by_id = {f["fact_id"]: f for f in facts}
    calc = Calculator(lib, tmp_path / "run", facts=by_id)
    return metrics.build_cards(MetricsOutput(cards=cards, refused=[]), calc, by_id, {}, **kw), calc


# ------------------------------------------------------------------ 1. method change
def test_detector_finds_a_source_that_switches_and_cohorts_that_overlap(lib):
    manifest = [{"file": "gate.csv", "kind": "table"}, {"file": "seg.csv", "kind": "table"}]
    found = {(s["file"], s["column"]): s for s in methods.detect_series_changes(lib, manifest)}
    assert found[("gate.csv", "source")]["kind"] == "switch" and found[("gate.csv", "source")]["switch_date"] == "2026-02-02"
    assert found[("seg.csv", "cohort")]["kind"] == "segments"
    ac = metrics.auto_conflicts(list(found.values()), [])
    assert any(c["kind"] == "different_method" and "register" in c["topic"] and "auto" in c["topic"] for c in ac)   # the switch is an auto-conflict


def test_a_card_whose_baseline_and_final_come_from_different_methods_is_refused(lib, tmp_path):
    f = [fact("F-1", "Definition of release lead time")]
    mixed = card(definition_fact_ids=["F-1"], derived=[CalcRequest(fn="difference", calc_id="C-chg", args_json=json.dumps({"a": "C-f", "b": "C-b"}))],
                 measurements=[calc_m("baseline", "C-b", "gate.csv", "value", {"source": "register"}), calc_m("final", "C-f", "gate.csv", "value", {"source": "auto"})])
    same = card(kpi_id="K8", definition_fact_ids=["F-1"],
                measurements=[calc_m("baseline", "C-b2", "gate.csv", "value", {"source": "auto", "date": {"between": ["2026-02-02", "2026-02-09"]}}),
                              calc_m("final", "C-f2", "gate.csv", "value", {"source": "auto", "date": {"between": ["2026-02-16", "2026-02-16"]}})])
    (cards, refusals), _ = build(lib, tmp_path, [mixed, same], f)
    bad, good = cards
    assert bad["claim_status"] == "refused" and "different measurement methods" in bad["refusal_reason"] and "'source'" in bad["refusal_reason"]
    assert bad["derived"] == [] and {"C-b", "C-f", "C-chg"} <= set(bad["unusable_calcs"])      # no change is shown; its figures cannot be cited
    assert good["claim_status"] == "usable" and good["method_change"] is None                   # one method throughout: fine
    assert any(r["item"] == "K9 method change" for r in refusals)


def test_a_window_that_straddles_the_switch_is_refused_too_and_so_is_a_cohort_swap(lib, tmp_path):
    f = [fact("F-1", "Definition")]
    straddle = card(definition_fact_ids=["F-1"], measurements=[calc_m("baseline", "C-b", "gate.csv", "value", None), calc_m("final", "C-f", "gate.csv", "value", {"source": "auto"})])
    swap = card(kpi_id="K7", definition_fact_ids=["F-1"], measurements=[calc_m("baseline", "C-b3", "seg.csv", "value", {"cohort": "old"}), calc_m("final", "C-f3", "seg.csv", "value", {"cohort": "new"})])
    (cards, _), _ = build(lib, tmp_path, [straddle, swap], f)
    assert [c["claim_status"] for c in cards] == ["refused", "refused"]
    assert "mixes" in cards[0]["refusal_reason"] and "cohort" in cards[1]["refusal_reason"]


# ------------------------------------------------------------------ 2. definition change -> context, not a result
def test_a_definition_change_makes_the_card_context_only_and_its_figures_uncitable(lib, tmp_path):
    f = [fact("F-1", "Reports can be logged from 15 Jun, so the count is not comparable", chunk="CH-2")]
    c = card(kpi_id="NM", title="Near-miss reports", definition_fact_ids=["F-1"], definition_changed=True, definition_change_fact_ids=["F-1", "F-404"],
             derived=[CalcRequest(fn="difference", calc_id="C-chg", args_json=json.dumps({"a": "C-f", "b": "C-b"}))],
             measurements=[calc_m("baseline", "C-b", "gate.csv", "value", {"source": "register"}), calc_m("final", "C-f", "gate.csv", "value", {"source": "register"})])
    (cards, _), _ = build(lib, tmp_path, [c], f)
    nm = cards[0]
    assert nm["claim_status"] == "context_only" and nm["status"] == "n/a" and nm["derived"] == [] and nm["definition_change_fact_ids"] == ["F-1"]
    assert {"C-b", "C-f", "C-chg"} <= set(nm["unusable_calcs"])
    sheet = metrics.render(cards, {x["fact_id"]: x for x in f}, {}, [])
    assert "CONTEXT, NOT A RESULT" in sheet
    # a flag with no valid cited fact is ignored and reported, not silently trusted
    (cards2, _), _ = build(lib, tmp_path, [card(definition_changed=True, definition_change_fact_ids=["F-404"], definition_fact_ids=["F-1"],
                                                measurements=[calc_m("baseline", "C-b9", "gate.csv", "value", {"source": "register"})])], f)
    assert cards2[0]["claim_status"] == "usable" and any("definition_changed" in e for e in cards2[0]["calc_errors"])


def test_the_verifier_refuses_to_cite_a_calculation_that_is_not_a_usable_result():
    ledger = [fact("F-1", "context")]
    calcs = [{"calc_id": "C-b", "display": "13.2 reports"}, {"calc_id": "C-ok", "display": "91.1%"}]
    ctx = verify.Context(ledger, calcs, None, [], banned=[], unusable={"C-b"})
    clean, refusals, claims = verify.verify_text("Reports averaged 13.2 reports [C-b].\nCompliance reached 91.1% [C-ok].", ctx)
    assert [c["cites"] for c in claims] == [["C-ok"]] and "not a usable result" in refusals[0]["reason"]


# ------------------------------------------------------------------ 3. target must cite a fact about the same measure
def test_a_target_from_another_measure_reads_none_set(lib, tmp_path):
    turnaround = fact("F-2", "CR-03 set a target of 15% reduction in truck turnaround time by end September", numbers=[15], chunk="CH-3")
    own = fact("F-3", "K1 target is at least 90% PPE compliance", numbers=[90], chunk="CH-4")
    det = card(kpi_id="DETENTION", title="Transporter detention cost reduction", definition_fact_ids=["F-2"], target_text="15% reduction in truck turnaround time",
               target_fact_ids=["F-2"], measurements=[calc_m("baseline", "C-1", "gate.csv", "value", {"source": "register"})])
    k1 = card(kpi_id="K1", title="PPE compliance rate", definition_fact_ids=["F-3"], target_text="at least 90%", target_fact_ids=["F-3"],
              measurements=[calc_m("baseline", "C-2", "gate.csv", "value", {"source": "register"})])
    tat = card(kpi_id="TAT", title="Truck turnaround time reduction", definition_fact_ids=["F-2"], target_text="15% reduction", target_fact_ids=["F-2"],
               measurements=[calc_m("baseline", "C-3", "gate.csv", "value", {"source": "register"})])
    (cards, refusals), _ = build(lib, tmp_path, [det, k1, tat], [turnaround, own])
    assert cards[0]["target_text"] == metrics.NONE_SET and cards[0]["target_fact_ids"] == []
    assert cards[1]["target_text"] == "at least 90%" and cards[2]["target_text"] == "15% reduction"      # same measure (id, or two title words)
    assert any(r["item"] == "DETENTION target" for r in refusals)


# ------------------------------------------------------------------ 4. a signed figure is the headline
CERT = fact("F-9", "K3 median alert acknowledgement was 4.9 minutes over the last 4 weeks and 3.5 minutes in the final week against a target of 3.0 minutes",
            quote="| K3 Median alert acknowledgement | n/a | 4.9 min (last 4 weeks); 3.5 min in final week | <= 3.0 min | Not met |",
            numbers=[(4.9, "min", "result last 4 weeks"), (3.5, "min", "result final week"), (3.0, "min", "target"), (4.0, "weeks", "measurement window")],
            source_type="acceptance_certificate", chunk="CH-9")


def k3(lib):
    (lib / "ack.csv").write_text("week,ack\n1,8.6\n5,4.2\n6,4.2\n7,4.2\n8,4.2\n", encoding="utf-8")
    return card(kpi_id="K3", title="Alert acknowledgement time", definition_fact_ids=["F-9"], target_text="<= 3.0 minutes", target_fact_ids=["F-9"], status="not_met", status_fact_ids=["F-9"],
                derived=[CalcRequest(fn="difference", calc_id="C-chg", args_json=json.dumps({"a": "C-f", "b": "C-b", "unit": " min"}))],
                measurements=[calc_m("baseline", "C-b", "ack.csv", "ack", {"week": 1}, label="Pilot baseline", window="weeks 1-2", unit=" min"),
                              calc_m("final", "C-f", "ack.csv", "ack", {"week": {"between": [5, 8]}}, label="Pilot final median acknowledgement time (last 4 pilot weeks)",
                                     window="last 4 pilot weeks", unit=" min")])


def test_the_signed_figure_is_the_headline_and_the_recalculation_is_a_working_note(lib, tmp_path):
    (cards, _), _ = build(lib, tmp_path, [k3(lib)], [CERT])
    c = cards[0]
    base, fin = c["measurements"]
    assert fin["headline"] == {"display": "4.9 min", "value": 4.9, "unit": "min", "fact_id": "F-9"} and fin["entry"]["display"] == "4.2 min"
    assert base["role"] == "other" and base["label"].startswith("Context, not a signed baseline")      # the signed source gives no baseline
    assert c["derived"] == [] and [w["calc_id"] for w in c["working_notes"]] == ["C-chg"] and {"C-b", "C-f", "C-chg"} <= set(c["unusable_calcs"])
    sheet = metrics.render(cards, {"F-9": CERT}, {}, [])
    row = next(l for l in sheet.splitlines() if l.startswith("| K3"))
    assert "4.9 min (signed figure, F-9)" in row and "4.2" not in row
    assert "working note (recalculated, NOT the headline): 4.2 min" in sheet


def test_the_writer_gets_the_signed_figure_not_the_recalculation(lib, tmp_path):
    (cards, _), _ = build(lib, tmp_path, [k3(lib)], [CERT])
    run = tmp_path / "wr"
    run.mkdir()
    (run / "ledger.jsonl").write_text(json.dumps(CERT) + "\n", encoding="utf-8")
    write_json(run / "redaction_map.json", {"forbidden_strings": [], "items": []})
    write_json(run / "rules.json", {"rules": [], "parameters": {"permitted_descriptor": "a manufacturer"}})
    (run / "results_cards.json").write_text(json.dumps(cards, default=str), encoding="utf-8")
    payload, _ = writer.build_payload(run)
    shown = [m["display"] for m in payload["results"][0]["measurements"]]
    assert shown == ["4.9 min"] and payload["calcs"] == []                                             # 4.2 never reaches the writer


# ------------------------------------------------------------------ 5. survey card built by code
def test_a_survey_card_is_built_by_code_with_counts_means_and_a_duplicate_caveat(tmp_path):
    d = tmp_path / "lib"
    d.mkdir()
    (d / "survey.csv").write_text("respondent,role,alerts_useful_1to5,noise_1to5,would_recommend,comment\n"
                                  "S1,Engineer,4,2,Yes,Works well\nS2,Engineer,5,1,Yes,Quiet now\nS3,Supervisor,3,3,Maybe,Too many alerts\n"
                                  "S4,Supervisor,4,2,Yes,Works well\n", encoding="utf-8")
    calc = Calculator(d, tmp_path / "run")
    [c] = metrics.build_survey_cards(calc, [{"file": "survey.csv", "source_type": "survey_responses"}], {})
    shown = {m["label"]: m["entry"]["display"] for m in c["measurements"]}
    assert shown["Respondents (n)"] == "4" and shown["Mean of alerts_useful_1to5 (1 = low, 5 = high)"] == "4.00" and shown["Mean of noise_1to5 (1 = low, 5 = high)"] == "2.00"
    assert shown["Answers 'Yes' to would_recommend"] == "3" and shown["Answers 'Maybe' to would_recommend"] == "1"
    assert "1 comment(s) repeat an earlier row" in c["caveat"] and c["claim_status"] == "usable_with_caveat"
    assert all(m["calc_id"] for m in c["measurements"])                                               # every figure has a calc id


@pytest.mark.skipif(not (LIBRARY / "supervisor_survey_sep2026.csv").exists(), reason="project library not present")
def test_the_real_survey_card_shows_4_17_and_1_94_and_15_2_1_with_n_18_and_the_duplicate_caveat(tmp_path):
    calc = Calculator(LIBRARY, tmp_path / "run")
    [c] = metrics.build_survey_cards(calc, [{"file": "supervisor_survey_sep2026.csv", "source_type": "survey_responses"}], {})
    shown = {m["label"]: m["entry"]["display"] for m in c["measurements"]}
    assert shown["Respondents (n)"] == "18"
    assert shown["Mean of alerts_useful_1to5 (1 = low, 5 = high)"] == "4.17" and shown["Mean of noise_1to5 (1 = low, 5 = high)"] == "1.94"
    answers = [shown[k] for k in ("Answers 'Yes' to would_recommend_other_unit", "Answers 'Maybe' to would_recommend_other_unit", "Answers 'No' to would_recommend_other_unit")]
    assert answers == ["15", "2", "1"]
    assert "4 comment(s) repeat an earlier row" in c["caveat"] and "quote only unique comments" in c["caveat"]


def test_an_llm_survey_card_is_dropped_in_favour_of_the_code_built_one(lib, tmp_path):
    (lib / "survey.csv").write_text("respondent,score_1to5\nS1,4\nS2,5\n", encoding="utf-8")
    llm_card = card(kpi_id="SURVEY", measurements=[calc_m("other", "C-s", "survey.csv", "score_1to5", None)])
    (cards, _), _ = build(lib, tmp_path, [llm_card], [fact("F-1", "x")], skip_files={"survey.csv"})
    assert cards == []
