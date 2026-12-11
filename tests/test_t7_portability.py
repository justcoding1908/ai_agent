"""T7 portability: a small library from a different industry runs through the unchanged engine and produces all six outputs.

The LLM is replaced by tests/fake_llm.py (deterministic, offline). Everything else is the real code: ingest, rulebook-first order,
fact checks, reconciler, calculator, exposure scan, redaction, writer rendering, verifier, media drawing and re-scan, approval
assembly, the two human gates and the locked export. Only a media wording file (config) is supplied for the new project.
"""
import json
import os
import re
from pathlib import Path

import pytest

from engine import gates, llm, orchestrator
from tests.fake_llm import fake_call_json

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "mini_library"
MEDIA_CFG = ROOT / "tests" / "fixtures" / "mini_media.yaml"


@pytest.fixture
def mini(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "call_json", fake_call_json)
    runs = tmp_path / "runs"
    first = orchestrator.run_pipeline("mini", FIXTURE, runs, workers=1, media_config=MEDIA_CFG)
    return runs, runs / "mini", first, tmp_path / "outbox"


def test_t7_analysis_runs_unchanged_and_halts_at_h1(mini):
    runs, run_dir, first, outbox = mini
    assert first["status"] == "awaiting_H1" and not outbox.exists()
    stages = orchestrator.logged_stages(run_dir)
    assert stages.index("rulebook") < stages.index("facts") < stages.index("reconcile")      # contract first, then the rest
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert {e["source_type"] for e in manifest["files"]} == {"contract_clause", "requirements_doc", "meeting_transcript", "metrics_export",
                                                             "sales_material", "acceptance_certificate"}   # classified from content alone
    rules = json.loads((run_dir / "rules.json").read_text(encoding="utf-8"))
    assert rules["parameters"]["review_business_days"] == 5 and rules["parameters"]["permitted_descriptor"] == "a European logistics company"
    results = (run_dir / "outputs" / "results_sheet.md").read_text(encoding="utf-8")
    assert "110 hours" in results and "40 hours" in results and "-70 hours" in results         # recomputed from the CSV by calc.py
    assert "REF-1" in results and "refused" in results.lower()                                 # the sales claim is a refused card
    spine = (run_dir / "outputs" / "story_spine.md").read_text(encoding="utf-8")
    assert spine.count("\n| 2026-") >= 3 and "review_transcript.txt" in spine
    exposure = (run_dir / "outputs" / "exposure_report.md").read_text(encoding="utf-8")
    assert "Northwind" in exposure and "client staff names" in exposure
    assert (run_dir / "calc_log.json").exists() and (run_dir / "conflicts.json").exists()


def test_t7_full_chain_produces_all_six_outputs_and_exports_only_after_both_gates(mini, tmp_path):
    runs, run_dir, _, outbox = mini
    gates.record_decision(run_dir, "H1", "approve", "Delivery Lead")
    second = orchestrator.run_pipeline("mini", FIXTURE, runs, workers=1, media_config=MEDIA_CFG, outbox=outbox)
    assert second["status"] == "awaiting_H2" and not outbox.exists()
    out = run_dir / "outputs"
    # 1-3 analysis outputs, 4 case study (three views) + champion note, 5 media (>= 3 assets), 6 approval message + sheet
    for name in ("story_spine.md", "results_sheet.md", "exposure_report.md", "case_study.md", "champion_note.md", "approval_message.md", "approval_sheet.md"):
        assert (out / name).stat().st_size > 200, name
    case = (out / "case_study.md").read_text(encoding="utf-8")
    assert case.count("\n## ") == 3                                                           # gatekeeper, user, buyer
    assert "110 hours" in case and "40 hours" in case
    for leaked in ("Northwind", "Dana", "Priya", "Sam Ortiz", "9 days"):
        assert leaked not in case, leaked                                                      # names redacted; the refused sales claim never appears
    assets = [p for p in (out / "media").iterdir() if p.name != "media_manifest.json"]
    assert len(assets) >= 3
    manifest = json.loads((out / "media" / "media_manifest.json").read_text(encoding="utf-8"))
    assert all(m["cites"] for m in manifest) and any(m["label"] == "Illustration" for m in manifest)
    sheet = (out / "approval_sheet.md").read_text(encoding="utf-8")
    assert "Please reply by" in sheet and "9 days to 1 day" in sheet and "Annex A" in sheet    # reply date, change log naming the removed claim, exact text
    assert "Marketing" in (out / "approval_message.md").read_text(encoding="utf-8")            # routed to the department the contract names
    # export stays locked until the second gate
    with pytest.raises(gates.ApprovalRequired):
        gates.export(run_dir, outbox)
    gates.record_decision(run_dir, "H2", "approve", "Account Owner")
    final = orchestrator.run_pipeline("mini", FIXTURE, runs, workers=1, media_config=MEDIA_CFG, do_export=True, outbox=outbox)
    assert final["status"] == "exported" and (outbox / "mini" / "case_study.md").exists() and (outbox / "mini" / "export_manifest.json").exists()


# project-specific vocabulary that must live only in config/ and tests/, never in engine/ or prompts/ (NF5)
PROJECT_WORDS = re.compile(r"\b(" + "".join(w.strip() + "|" for w in os.environ.get("CASE_ENGINE_PRIVATE_WORDS", "").split(",") if w.strip()) + r"mtpa|weighbridge|helmets?|vests?|gangs?|suraksha|pulleys?|"
                           r"anpr|whatsapp|kiln|ppe|lti|ltis|nvr|cement)\b", re.IGNORECASE)


def test_nf5_no_project_specific_strings_in_engine_or_prompts():
    hits = []
    for path in list((ROOT / "engine").rglob("*.py")) + [p for p in (ROOT / "prompts").glob("*.md") if p.name != "CHANGELOG.md"]:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PROJECT_WORDS.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()[:90]}")
    assert not hits, "project-specific words found in engine/ or prompts/:\n" + "\n".join(hits)
