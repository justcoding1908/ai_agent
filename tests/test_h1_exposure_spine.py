"""H1 rejection tests: exposure must flag a state name and a competitor-distance line; the spine must carry the key milestones;
the reconciler stage records code-detected series changes; the calculator counts rows. Offline: the real-run tests copy the
analysed run's files to a temp folder and use the cached model output (no API call)."""
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from engine.agents import exposure, reconcile, timeline
from engine.calc import Calculator
from engine.runio import write_json
from engine.schemas import ExposureOutput, ReconcileOutput

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "runs" / "run_final"
CFG = yaml.safe_load((ROOT / "config" / "exposure_patterns.yaml").read_text(encoding="utf-8"))
needs_run = pytest.mark.skipif(not (RUN / "ledger.jsonl").exists(), reason="no analysed run on this machine")


def test_patterns_flag_state_names_and_distances_to_a_landmark():
    chunk = {"chunk_id": "CH-1", "file": "a.md", "kind": "text", "line_start": 1, "text": "The unit in Kerala is near Goa.\nOur competitor's plant is thirty kilometres from here, the depot 12 km away."}
    hits = exposure.scan_patterns([chunk], [], CFG)
    assert {"Kerala", "Goa"} <= set(hits["region_name"]) and {"thirty kilometres", "12 km"} <= set(hits["distance_to_landmark"])
    assert hits["region_name"]["Kerala"][0]["loc"] == "line 1" and hits["distance_to_landmark"]["thirty kilometres"][0]["loc"] == "line 2"


@needs_run
def test_the_exposure_report_for_the_real_library_contains_the_state_name_and_the_competitor_distance_line(tmp_path, monkeypatch):
    for name in ("chunks.jsonl", "ledger.jsonl", "rules.json"):
        shutil.copy(RUN / name, tmp_path / name)
    monkeypatch.setattr(exposure.llm, "call_json", lambda *a, **k: ExposureOutput(items=[], refused=[]))   # the deterministic scan alone must find them
    monkeypatch.setattr(exposure.llm, "prompt_version", lambda a: "t")
    res = exposure.run(tmp_path)
    items = {i["item"]: i for i in res["items"]}
    assert {"Kerala", "Goa"} <= set(items["region name"]["exact_strings"]) and items["region name"]["action"] == "drop"
    assert any("kilomet" in s for s in items["distance to landmark"]["exact_strings"])
    rules = {r["rule_id"]: r for r in json.loads((RUN / "rules.json").read_text(encoding="utf-8"))["rules"]}
    assert [rules[r]["clause"] for r in items["region name"]["rule_ids"]] and any("15.2(b)" in rules[r]["clause"] for r in items["region name"]["rule_ids"])
    report = (tmp_path / "outputs" / "exposure_report.md").read_text(encoding="utf-8")
    assert "Kerala" in report and "thirty kilometres" in report and "distance to landmark" in report
    forbidden = json.loads((tmp_path / "redaction_map.json").read_text(encoding="utf-8"))["forbidden_strings"]
    assert "Kerala" in forbidden and any("kilomet" in s for s in forbidden)         # and the verifier will cut any draft that uses them


# (label, date window, keyword in the row or None): the milestones named in the SRD story spine
MILESTONES = [
    ("first email", "2026-01-28", "2026-01-29", None), ("discovery call", "2026-02-06", "2026-02-06", None),
    ("request for quotation", "2026-02-14", "2026-02-14", r"RFQ|quotation"), ("security review", "2026-02-17", "2026-03-02", r"egress|jump host|WhatsApp|security|IT-OT|IT and OT"),
    ("proposal", "2026-02-24", "2026-02-24", r"proposal|PROP|Phase"), ("contract effective", "2026-03-02", "2026-03-02", None),
    ("signed requirements v2", "2026-03-05", "2026-03-05", r"BRD|requirements|target"), ("EHS head change", "2026-03-31", "2026-04-08", r"Head EHS|stepped down|last day|took over|joined|handover"),
    ("proof-of-concept review", "2026-04-17", "2026-04-17", None), ("CR-01 kiln added", "2026-04-22", "2026-04-28", r"CR-01|kiln"),
    ("CR-02 face module removed", "2026-05-20", "2026-06-02", r"CR-02|face"), ("incident INC-0611", "2026-06-09", "2026-06-12", r"INC-0611|outage|stream"),
    ("steering committee", "2026-06-26", "2026-06-26", None), ("CR-03 gate analytics", "2026-07-02", "2026-07-09", r"CR-03|gate"),
    ("pilot acceptance with conditions", "2026-07-06", "2026-07-06", r"accept"), ("quarterly review", "2026-09-18", "2026-09-18", None),
    ("permission thread", "2026-09-24", "2026-09-30", r"case study|permission|publish|Legal|LinkedIn|Comms"),
]


@needs_run
def test_the_story_spine_for_the_real_library_contains_every_key_milestone(tmp_path, monkeypatch):
    cache = sorted((RUN / "llm_cache").glob("timeline_*.json"), key=lambda p: p.stat().st_mtime)
    if not cache:
        pytest.skip("no cached timeline output")
    shutil.copy(RUN / "ledger.jsonl", tmp_path / "ledger.jsonl")
    newest = cache[-1].read_text(encoding="utf-8")                                              # replay the latest model answer: offline even after a prompt edit
    monkeypatch.setattr(timeline.llm, "call_json", lambda agent, schema, *a, **k: schema.model_validate_json(newest))
    monkeypatch.setattr(timeline.llm, "prompt_version", lambda a: "t")
    timeline.run(tmp_path)                                                                       # coverage check and event-date correction run on it
    rows = [(l.split("|")[1].strip(), l) for l in (tmp_path / "outputs" / "story_spine.md").read_text(encoding="utf-8").splitlines() if l.startswith("| 2026-")]
    missing = [label for label, lo, hi, kw in MILESTONES
               if not any(lo <= d <= hi and (kw is None or re.search(kw, line, re.IGNORECASE)) for d, line in rows)]
    assert not missing, f"milestones missing from the spine: {missing}"


def test_the_coverage_check_adds_a_dated_signed_source_decision_the_model_left_out():
    by_id = {"F-1": {"fact_id": "F-1", "date": "2026-06-12", "type": "incident", "claim": "Outage on many streams", "actor": None, "status": "current", "source_rank": 3, "verified_by": "quote_match"},
             "F-2": {"fact_id": "F-2", "date": "2026-06-12", "type": "incident", "claim": "A sales remark", "actor": None, "status": "current", "source_rank": 5, "verified_by": "quote_match"},
             "F-3": {"fact_id": "F-3", "date": None, "type": "decided", "claim": "Undated", "actor": None, "status": "current", "source_rank": 1, "verified_by": "quote_match"}}
    added = timeline.coverage_rows(by_id, [])
    assert [r["fact_ids"] for r in added] == [["F-1"]] and added[0]["auto"]                      # only a dated, trusted-source fact
    assert timeline.coverage_rows(by_id, [{"fact_ids": ["F-1"]}]) == []                           # nothing added once it is on the spine


def test_the_reconciler_stage_records_series_changes_found_by_code(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "gate.csv").write_text("date,source,value\n2026-01-05,register,100\n2026-02-02,auto,70\n", encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    write_json(run / "manifest.json", {"files": [{"file": "gate.csv", "kind": "table"}]})
    (run / "ledger.jsonl").write_text(json.dumps({"fact_id": "F-1", "file": "a.md", "loc": "line 1", "quote": "q", "claim": "c", "type": "context", "date": None, "actor": None,
                                                  "chunk_id": "CH-1", "source_type": "email_thread", "source_rank": 4, "status": "current", "superseded_by": None,
                                                  "numbers": [], "entities": [], "assumption": False, "verified_by": "quote_match"}) + "\n", encoding="utf-8")
    seen = {}

    def stub(agent, schema, payload, run_dir, **kw):
        seen.update(payload["series_changes"][0])
        return ReconcileOutput(conflicts=[], refused=[])

    monkeypatch.setattr(reconcile.llm, "call_json", stub)
    monkeypatch.setattr(reconcile.llm, "prompt_version", lambda a: "t")
    res = reconcile.run(run, lib)
    assert seen["kind"] == "switch" and seen["column"] == "source"                                # the model is shown the switch
    assert json.loads((run / "conflicts.json").read_text(encoding="utf-8"))["series_changes"][0]["switch_date"] == "2026-02-02"
    assert res["series_changes"]


def test_count_rows_counts_matching_rows_and_logs_them(tmp_path):
    (tmp_path / "t.csv").write_text("a,b\nx,1\ny,2\nx,3\n", encoding="utf-8")
    calc = Calculator(tmp_path, tmp_path / "run")
    e = calc.count_rows("C-n", "t.csv", where={"a": "x"})
    assert e["display"] == "2" and e["rows_used"] == 2 and e["row_lines"] == [2, 4]
    assert calc.count_rows("C-all", "t.csv")["display"] == "3"
