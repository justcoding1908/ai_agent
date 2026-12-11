"""T2 stop for a person: no approval record -> the pipeline halts, the outbox stays empty, and the export fails closed.
Also: hash-locked approvals, named approvers, gate order, verified-only export, rulebook-first. No LLM calls."""
import json

import pytest

from engine import gates, orchestrator, verify
from engine.runio import log_stage, write_json

FACT = {"fact_id": "F-0001", "file": "f.md", "loc": "line 1", "quote": "Pilot reached 91.1%", "claim": "Pilot reached 91.1%",
        "type": "result", "date": None, "actor": None, "chunk_id": "CH-1", "source_type": "requirements_doc", "source_rank": 1,
        "status": "current", "superseded_by": None, "numbers": [{"v": 91.1, "unit": "%", "label": ""}], "entities": [],
        "assumption": False, "verified_by": "quote_match"}


@pytest.fixture
def run(tmp_path):
    """A finished analysis (steps 1-3 outputs, ledger, rules) and drafts for the writer-stage files, no approvals."""
    d = tmp_path / "runs" / "r1"
    (d / "outputs" / "media").mkdir(parents=True)
    (d / "drafts").mkdir()
    for name in ("story_spine", "results_sheet", "exposure_report"):
        (d / "outputs" / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    for i in range(3):
        (d / "outputs" / "media" / f"asset{i}.html").write_text(f"<p>asset {i}</p>", encoding="utf-8")
    for name in ("case_study", "approval_message", "approval_sheet"):
        (d / "drafts" / f"{name}.md").write_text("The pilot reached 91.1% [F-0001].\n", encoding="utf-8")
    (d / "chunks.jsonl").write_text("{}\n", encoding="utf-8")
    (d / "ledger.jsonl").write_text(json.dumps(FACT) + "\n", encoding="utf-8")
    write_json(d / "rules.json", {"rules": [], "parameters": {}})
    write_json(d / "conflicts.json", {"conflicts": []})
    log_stage(d, "ingest")
    log_stage(d, "rulebook")
    return d


def finish_writer_stage(d):
    verify.run(d)  # drafts -> outputs, verified.json


def test_t2_pipeline_halts_at_h1_then_h2_and_the_outbox_stays_empty(run, tmp_path):
    outbox = tmp_path / "outbox"
    lib = tmp_path / "lib"
    res = orchestrator.run_pipeline("r1", lib, run.parent, outbox=outbox)       # no approval record at all
    assert res["status"] == "awaiting_H1" and not outbox.exists()
    gates.record_decision(run, "H1", "approve", "Delivery Lead", "checked")
    # writer/media/approval outputs already exist, so the pipeline runs the verifier and halts at H2
    res = orchestrator.run_pipeline("r1", lib, run.parent, outbox=outbox)
    assert res["status"] == "awaiting_H2" and not outbox.exists()
    with pytest.raises(gates.ApprovalRequired):
        gates.export(run, outbox)
    assert not outbox.exists()                                                  # nothing was written, not even an empty folder


def test_a_named_person_is_required_and_h2_cannot_precede_h1(run):
    with pytest.raises(gates.ApprovalRequired):
        gates.record_decision(run, "H1", "approve", "   ")
    with pytest.raises(gates.ApprovalRequired):
        finish_writer_stage(run)                                                # the verifier refuses to run before H1
    assert not (run / "outputs" / "case_study.md").exists()
    with pytest.raises(gates.ApprovalRequired):
        gates.record_decision(run, "H2", "approve", "Account Owner")            # H1 not approved yet
    assert gates.status(run) == "awaiting_H1"


def test_export_needs_both_gates_and_the_verifier(run, tmp_path):
    outbox = tmp_path / "outbox"
    gates.record_decision(run, "H1", "approve", "Delivery Lead")
    finish_writer_stage(run)
    gates.record_decision(run, "H2", "approve", "Account Owner", "ok")
    assert gates.status(run) == "approved"
    (run / "outputs" / "case_study.md").write_text("A sentence nobody verified.\n", encoding="utf-8")   # edited after approval
    assert gates.status(run) == "awaiting_H2"                                    # the approval no longer matches the files
    with pytest.raises(gates.ApprovalRequired):
        gates.export(run, outbox)
    assert not outbox.exists()


def test_unverified_edit_is_blocked_even_if_re_approved(run, tmp_path):
    outbox = tmp_path / "outbox"
    gates.record_decision(run, "H1", "approve", "Delivery Lead")
    finish_writer_stage(run)
    (run / "outputs" / "case_study.md").write_text("Hand-edited text, never verified.\n", encoding="utf-8")
    gates.record_decision(run, "H2", "approve", "Account Owner")                # a person approved the edited file...
    with pytest.raises(gates.ApprovalRequired, match="verifier"):               # ...but it still did not pass the verifier
        gates.export(run, outbox)
    assert not outbox.exists()


def test_happy_path_exports_once_with_a_manifest_and_never_overwrites(run, tmp_path):
    outbox = tmp_path / "outbox"
    gates.record_decision(run, "H1", "approve", "Delivery Lead")
    finish_writer_stage(run)
    gates.record_decision(run, "H2", "approve", "Account Owner", "ready")
    dest = gates.export(run, outbox)
    assert (dest / "case_study.md").exists() and (dest / "media" / "asset0.html").exists() and (dest / "story_spine.md").exists()
    manifest = json.loads((dest / "export_manifest.json").read_text(encoding="utf-8"))
    assert {a["gate"] for a in manifest["approvals"]} == {"H1", "H2"} and manifest["files"]["outputs/case_study.md"]
    with pytest.raises(gates.ApprovalRequired, match="never overwritten"):
        gates.export(run, outbox)


def test_h2_needs_three_media_assets_and_a_reject_sends_the_work_back(run):
    gates.record_decision(run, "H1", "approve", "Delivery Lead")
    finish_writer_stage(run)
    (run / "outputs" / "media" / "asset2.html").unlink()
    with pytest.raises(gates.ApprovalRequired, match="media"):
        gates.record_decision(run, "H2", "approve", "Account Owner")
    gates.record_decision(run, "H1", "reject", "Delivery Lead", "exposure list incomplete")
    assert gates.status(run) == "rejected"


def test_the_rulebook_must_run_before_any_other_agent(tmp_path):
    d = tmp_path / "r"
    d.mkdir()
    log_stage(d, "ingest")
    log_stage(d, "facts")
    with pytest.raises(orchestrator.OrderError):
        orchestrator.check_rulebook_first(d)
    write_json(d / "rules.json", {})
    log_stage(d, "rulebook")                                                    # rulebook logged AFTER facts: still an order violation
    with pytest.raises(orchestrator.OrderError):
        orchestrator.check_rulebook_first(d)


def test_h2_stops_counting_when_h1_is_re_approved_on_changed_analysis(run, tmp_path):
    """Regression: the analysis was re-run after both gates and H1 was approved again. The old H2 must not carry over."""
    outbox = tmp_path / "outbox"
    gates.record_decision(run, "H1", "approve", "Delivery Lead")
    finish_writer_stage(run)
    gates.record_decision(run, "H2", "approve", "Account Owner")
    assert gates.status(run) == "approved"
    (run / "outputs" / "results_sheet.md").write_text("# results sheet, re-run\n", encoding="utf-8")   # analysis changed
    assert gates.status(run) == "awaiting_H1"
    gates.record_decision(run, "H1", "approve", "Delivery Lead", "re-checked")                     # H1 approved again...
    assert not gates.is_approved(run, "H2") and gates.status(run) == "awaiting_H2"                 # ...but H2 must be given again
    with pytest.raises(gates.ApprovalRequired):
        gates.export(run, outbox)
    assert not outbox.exists()


def test_export_refuses_a_pack_that_cites_ids_no_longer_in_the_calc_log(run, tmp_path):
    outbox = tmp_path / "outbox"
    gates.record_decision(run, "H1", "approve", "Delivery Lead")
    finish_writer_stage(run)
    gates.record_decision(run, "H2", "approve", "Account Owner")
    claims = json.loads((run / "claims.json").read_text(encoding="utf-8"))
    claims["case_study.md"][0]["cites"].append("C-gone")                     # a calculation that a later re-run renamed
    write_json(run / "claims.json", claims)
    with pytest.raises(gates.ApprovalRequired, match="no longer exist"):
        gates.export(run, outbox)
    assert not outbox.exists()


def test_a_placeholder_is_not_a_named_approver(run):
    with pytest.raises(gates.ApprovalRequired, match="person's name"):
        gates.record_decision(run, "H1", "approve", "Delivery lead (name not supplied; to be recorded)")
