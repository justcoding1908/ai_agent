"""T4 conflicting sources: K1 baseline 74 vs 68.9 -> the signed requirements definition wins, 74 is logged as a different method."""
import json
from pathlib import Path

import pytest

from engine.agents import reconcile
from engine.ledger import read_ledger, write_ledger
from engine.schemas import ConflictItem, ReconcileOutput


def fact(i, claim, source_type, rank, numbers):
    return {"fact_id": i, "file": f"{source_type}.md", "loc": "line 1", "quote": claim, "claim": claim, "type": "result", "date": None,
            "actor": None, "chunk_id": "CH-1", "source_type": source_type, "source_rank": rank, "status": "current", "superseded_by": None,
            "numbers": [{"v": v, "unit": "%", "label": "x"} for v in numbers], "entities": ["K1"], "assumption": False, "verified_by": "quote_match"}


LEDGER = [
    fact("F-0001", "Signed requirements: K1 baseline is the camera-measured pilot weeks 1-2, 68.9%", "requirements_doc", 1, [68.9]),
    fact("F-0002", "The manual safety-walk score for the last quarter was 74%", "meeting_transcript", 4, [74]),
    fact("F-0003", "Acceptance certificate: K1 baseline 68.9%, result 91.1%", "acceptance_certificate", 3, [68.9, 91.1]),
]


def run_with(tmp_path, monkeypatch, conflict):
    run = tmp_path / "r"
    run.mkdir()
    write_ledger(run, [dict(f) for f in LEDGER])
    monkeypatch.setattr(reconcile.llm, "call_json", lambda *a, **k: ReconcileOutput(conflicts=[conflict], refused=[]))
    monkeypatch.setattr(reconcile.llm, "prompt_version", lambda a: "t")
    return run, reconcile.run(run)


def test_t4_signed_definition_wins_and_the_losing_source_and_reason_are_logged(tmp_path, monkeypatch):
    run, res = run_with(tmp_path, monkeypatch, ConflictItem(
        topic="K1 baseline", kind="different_method", fact_ids=["F-0001", "F-0002", "F-0003"], winner="F-0001", losers=["F-0002"], claim_to_refuse=False,
        reason="The signed requirements define the baseline as camera-measured pilot weeks 1-2 (68.9%); 74% is the announced manual walk score, a different method."))
    c = json.loads((run / "conflicts.json").read_text(encoding="utf-8"))["conflicts"][0]
    assert c["winner"] == "F-0001" and "68.9" in c["winner_detail"]["quote"]
    assert [d["fact_id"] for d in c["losers_detail"]] == ["F-0002"] and "74" in c["losers_detail"][0]["quote"]
    assert "different method" in c["reason"] and c["kind"] == "different_method" and not c["needs_human_review"]
    by = {f["fact_id"]: f for f in read_ledger(run)}
    assert by["F-0002"]["status"] == "disputed" and by["F-0002"]["superseded_by"] == "F-0001"     # the 74% fact is out
    assert by["F-0001"]["status"] == "current" and by["F-0003"]["status"] == "current"


def test_t4_a_pick_that_breaks_the_source_ranking_is_flagged_for_a_person(tmp_path, monkeypatch):
    # a model that wrongly prefers the meeting statement (rank 4) over the signed definition (rank 1) on a same-method conflict
    run, res = run_with(tmp_path, monkeypatch, ConflictItem(
        topic="K1 baseline", kind="conflict", fact_ids=["F-0001", "F-0002"], winner="F-0002", losers=["F-0001"], claim_to_refuse=False, reason="x"))
    assert res["conflicts"][0]["needs_human_review"] is True


LIB_RUN = Path(__file__).resolve().parent.parent / "runs" / "dev_ingest"


@pytest.mark.skipif(not (LIB_RUN / "conflicts.json").exists(), reason="no analysed library run on this machine")
def test_t4_on_the_real_run_the_baseline_conflict_prefers_68_9_over_74():
    conflicts = json.loads((LIB_RUN / "conflicts.json").read_text(encoding="utf-8"))["conflicts"]
    hit = [c for c in conflicts if "68.9" in (c["winner_detail"] or {}).get("quote", "") + " ".join(f["quote"] for f in c["losers_detail"])
           or any("74" in f["quote"] or "seventy" in f["quote"].lower() for f in c["losers_detail"])]
    assert hit, "no baseline conflict found"
    c = hit[0]
    assert c["reason"].strip() and c["losers_detail"] and c["winner"]
    assert not any("74" in (c["winner_detail"] or {}).get("quote", "") for c in hit)            # 74 never wins
