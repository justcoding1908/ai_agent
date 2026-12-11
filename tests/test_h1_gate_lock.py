"""Writing must never happen before H1 is approved (SRD B12 / NF4): the writer, media, approval packager and claim verifier
refuse to run, and leave no output behind, unless the run has a valid H1 approval. Also: the run box hides dev/test runs, and
the H2 tab shows only a lock message until H1 is approved. Offline (fake LLM)."""
import json
from pathlib import Path

import pytest

from engine import gates, llm, orchestrator
from engine.agents import approval, media, writer
from engine.runio import visible_runs
from engine import verify
from tests.fake_llm import fake_call_json

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "mini_library"
MEDIA_CFG = ROOT / "tests" / "fixtures" / "mini_media.yaml"

WRITING_OUTPUTS = ["drafts", "claims.json", "verified.json", "outputs/case_study.md", "outputs/champion_note.md",
                   "outputs/approval_message.md", "outputs/approval_sheet.md", "outputs/media"]


@pytest.fixture
def awaiting_h1(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "call_json", fake_call_json)
    runs = tmp_path / "runs"
    res = orchestrator.run_pipeline("mini", FIXTURE, runs, workers=1, media_config=MEDIA_CFG)
    assert res["status"] == "awaiting_H1"
    return runs / "mini"


def nothing_written(run_dir: Path) -> list[str]:
    return [rel for rel in WRITING_OUTPUTS if (run_dir / rel).exists()]


def test_the_writer_stage_raises_at_awaiting_h1_and_writes_nothing(awaiting_h1):
    assert nothing_written(awaiting_h1) == []
    with pytest.raises(gates.ApprovalRequired, match="writer refused"):
        writer.run(awaiting_h1)
    assert nothing_written(awaiting_h1) == []


@pytest.mark.parametrize("stage,call", [
    ("media", lambda d: media.run(d, ocr=False, cfg_path=MEDIA_CFG)),
    ("approval packager", lambda d: approval.run(d)),
    ("claim verifier", lambda d: verify.run(d)),
])
def test_media_approval_and_verifier_also_refuse_before_h1(awaiting_h1, stage, call):
    with pytest.raises(gates.ApprovalRequired, match=f"{stage} refused"):
        call(awaiting_h1)
    assert nothing_written(awaiting_h1) == []


def test_a_rejected_h1_still_blocks_writing(awaiting_h1):
    gates.record_decision(awaiting_h1, "H1", "reject", "Delivery Lead", "not good enough")
    with pytest.raises(gates.ApprovalRequired):
        writer.run(awaiting_h1)
    assert nothing_written(awaiting_h1) == []


def test_an_h1_approval_goes_stale_when_a_reviewed_file_changes(awaiting_h1):
    gates.record_decision(awaiting_h1, "H1", "approve", "Delivery Lead", "ok")
    (awaiting_h1 / "outputs" / "results_sheet.md").write_text("edited after approval\n", encoding="utf-8")      # hash no longer matches
    with pytest.raises(gates.ApprovalRequired, match="writer refused"):
        writer.run(awaiting_h1)
    assert nothing_written(awaiting_h1) == []
    res = orchestrator.run_pipeline("mini", FIXTURE, awaiting_h1.parent, media_config=MEDIA_CFG)
    assert res["status"] == "awaiting_H1" and nothing_written(awaiting_h1) == []                                # and the pipeline halts instead


def test_the_pipeline_writes_only_after_a_valid_h1_approval(awaiting_h1):
    gates.record_decision(awaiting_h1, "H1", "approve", "Delivery Lead", "ok")
    res = orchestrator.run_pipeline("mini", FIXTURE, awaiting_h1.parent, media_config=MEDIA_CFG)
    assert res["status"] == "awaiting_H2" and (awaiting_h1 / "outputs" / "case_study.md").exists()


# ------------------------------------------------------------------ run box
def test_dev_test_and_do_not_use_runs_are_hidden_and_the_default_comes_first():
    cfg = {"hide_prefixes": ["dev_", "test_"], "hide_contains": ["DO_NOT_USE"], "default_run": "run_final"}
    names = ["dev_ingest", "test_x", "run_lite_partial_DO_NOT_USE", "demo_t1", "run_final", "run_old"]
    shown, idx = visible_runs(names, cfg)
    assert shown == ["run_old", "run_final", "demo_t1"] and shown[idx] == "run_final"
    assert visible_runs(["dev_a"], cfg) == ([], 0)                                   # nothing to offer is not an error
    assert visible_runs(["run_a", "run_b"], {"default_run": "run_final"})[1] == 0    # default missing: first run


# ------------------------------------------------------------------ UI
def test_ui_locks_h2_and_the_writing_outputs_until_h1_is_approved(awaiting_h1, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("CASE_ENGINE_RUNS_DIR", str(awaiting_h1.parent))
    at = AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=60).run()
    assert not at.exception and at.sidebar.selectbox[0].value == "mini"
    h2 = next(t for t in at.tabs if t.label == "H2: pack + export")
    assert [i.value for i in h2.info] == ["Locked until H1 is approved"]
    assert len(h2.expander) == 0 and len(h2.button) == 0 and not [m for m in h2.markdown if "Media" in m.value or "H2 status" in m.value]
    outputs = next(t for t in at.tabs if t.label == "Outputs")
    assert {e.label for e in outputs.expander} <= {"outputs/story_spine.md", "outputs/results_sheet.md", "outputs/exposure_report.md"}


needs_runs = pytest.mark.skipif(not (ROOT / "runs" / "run_final" / "chunks.jsonl").exists(), reason="no analysed run on this machine")


@needs_runs
def test_ui_offers_only_visible_runs_and_defaults_to_run_final():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=60).run()
    box = at.sidebar.selectbox[0]
    assert not at.exception and box.value == "run_final"
    assert not any(o.startswith(("dev_", "test_", "demo_")) or "DO_NOT_USE" in o for o in box.options)
