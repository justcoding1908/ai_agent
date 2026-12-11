"""The Streamlit views are understandable and honest: the overview shows the chain and the gates, a claim can be traced to its quote or
calculation, refused claims and conflicts are listed, and nothing written is visible before H1. Helpers are tested directly; the app is
rendered with Streamlit's test runner (offline)."""
import json
from pathlib import Path

import pytest

from engine import llm, orchestrator
from tests.fake_llm import fake_call_json
from ui import helpers as H

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "mini_library"
MEDIA_CFG = ROOT / "tests" / "fixtures" / "mini_media.yaml"


@pytest.fixture
def mini(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "call_json", fake_call_json)
    runs = tmp_path / "runs"
    orchestrator.run_pipeline("mini", FIXTURE, runs, workers=1, media_config=MEDIA_CFG)
    return runs, runs / "mini"


def test_pipeline_rows_lock_the_writing_stages_until_h1_and_put_the_gates_in_order(mini):
    _, run = mini
    rows = H.pipeline_rows(run, False, False, False, {})
    names = [r["Step"] for r in rows]
    assert names.index("A1 Rulebook") < names.index("A2 Fact extractor") < names.index("H1  Human gate") < names.index("A7 Writer") < names.index("H2  Human gate")
    by = {r["Step"]: r for r in rows}
    assert by["A1 Rulebook"]["Status"] == "done" and by["A7 Writer"]["Status"] == "locked until H1" and by["H1  Human gate"]["Status"] == "waiting for a person"
    assert by["Export to outbox/"]["Status"] == "locked until H2"
    assert H.contract_first(run)


def test_output_rows_do_not_reveal_writing_outputs_before_h1(mini):
    _, run = mini
    rows = {r["Output"]: r["Status"] for r in H.output_rows(run, False)}
    assert rows["1. Story spine"] == "made" and rows["4. Case study (three versions) + champion note"] == "locked until H1"
    assert rows["6. Approval message + approval sheet"] == "locked until H1"


def test_lookup_resolves_facts_and_calculations_and_unknown_ids_are_none(mini):
    _, run = mini
    fact = json.loads((run / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
    got = H.lookup(run, fact["fact_id"].lower())
    assert got["kind"] == "fact" and got["quote"] == fact["quote"] and got["file"] == fact["file"]
    calc = json.loads((run / "calc_log.json").read_text(encoding="utf-8"))[0]
    assert H.lookup(run, calc["calc_id"])["kind"] == "calc" and H.lookup(run, calc["calc_id"])["display"] == calc["display"]
    assert H.lookup(run, "F-9999") is None and H.lookup(run, "nonsense") is None


def test_case_study_splits_into_reader_versions_only_when_the_shape_matches():
    md = "# Case study\n\n## One\n\na\n\n### sub\n\nb\n\n## Two\n\nc\n\n## Three\n\nd\n"
    parts = H.split_case_study(md, ["gatekeeper", "user", "buyer"])
    assert list(parts) == ["gatekeeper", "user", "buyer"] and parts["gatekeeper"].startswith("## One") and "### sub" in parts["gatekeeper"]
    assert parts["buyer"].strip().endswith("d")
    assert H.split_case_study(md, ["gatekeeper", "user"]) is None                                    # more sections than readers
    assert list(H.split_case_study(md, ["gatekeeper", "user", "buyer", "champion"])) == ["gatekeeper", "user", "buyer"]   # champion has its own file


def test_claim_label_is_short_and_flat_for_table_rows():
    c = {"claim_id": "CL-007", "text": "| Item | " + "very long text " * 30 + " |"}
    label = H.claim_label(c)
    assert label.startswith("CL-007") and "|" not in label and len(label) < 130


def test_ui_overview_shows_the_chain_and_locked_stages_for_a_run_awaiting_h1(mini, monkeypatch):
    from streamlit.testing.v1 import AppTest

    runs, run = mini
    monkeypatch.setenv("CASE_ENGINE_RUNS_DIR", str(runs))
    at = AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=60).run()
    assert not at.exception
    over = at.tabs[0]
    assert any("Contract first:" in m.value and "yes" in m.value for m in over.markdown)
    chain = over.dataframe[0].value
    assert chain.loc[chain["Step"] == "A7 Writer", "Status"].iloc[0] == "locked until H1"
    trace = next(t for t in at.tabs if t.label == "Trace a claim")
    assert all(s.label != "Sentence" for s in trace.selectbox)                                   # no sentences listed before H1
    refused = next(t for t in at.tabs if t.label == "Refused + conflicts")
    assert any("Locked until H1" in i.value for i in refused.info)


def _h1_valid() -> bool:
    from engine import gates
    run = ROOT / "runs" / "run_final"
    return (run / "ledger.jsonl").exists() and gates.is_approved(run, "H1")


needs_run = pytest.mark.skipif(not _h1_valid(), reason="no run on this machine with a currently valid H1 approval")


@needs_run
def test_ui_real_run_traces_a_claim_to_a_quote_and_lists_refusals_and_conflicts():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=90).run()
    assert not at.exception
    trace = next(t for t in at.tabs if t.label == "Trace a claim")
    doc = next(s for s in trace.selectbox if s.label == "Document")
    at = doc.select("case_study.md").run()
    trace = next(t for t in at.tabs if t.label == "Trace a claim")
    assert any(m.value.startswith("**F-") and "source type" in m.value for m in trace.markdown)       # file, line, rank
    assert any(m.value.startswith("> ") for m in trace.markdown)                                         # the exact quote
    refused = next(t for t in at.tabs if t.label == "Refused + conflicts")
    assert len(refused.dataframe) >= 3 and all(len(df.value) > 0 for df in refused.dataframe[:3])
    outputs = next(t for t in at.tabs if t.label == "Outputs")
    assert any(i.value.startswith("**Reader:**") for i in outputs.info)                                  # reader question + fear shown
