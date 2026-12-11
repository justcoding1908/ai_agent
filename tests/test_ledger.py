"""A2/A3 deterministic checks with the LLM stubbed: a fact needs a verbatim quote and its numbers must be in the quote."""
import json

from engine.agents import facts as facts_agent
from engine.agents import reconcile
from engine.ledger import file_line_of, numbers_in, read_ledger, verify_numbers, write_ledger
from engine.schemas import (ConflictItem, FactCandidate, FactNumber, FactsOutput, ReconcileOutput)

TEXT = "Header line\n\n**From:** A\nThe target was cut from 95% to 90% on 5 Mar.\nSeven weeks of pilot done."
CHUNK = {"chunk_id": "CH-0001", "file": "f.md", "kind": "text", "source_type": "email_thread", "line_start": 10,
         "line_end": 14, "loc": "lines 10-14", "seq": 1, "text": TEXT}


def test_quote_is_pinned_to_the_exact_file_line():
    assert file_line_of(CHUNK, "target was cut from 95% to 90%") == 13
    assert file_line_of(CHUNK, "From: A") == 12          # markdown asterisks are ignored
    assert file_line_of(CHUNK, "the target was NOT cut") is None


def test_table_chunk_line_mapping_skips_the_repeated_header():
    chunk = {**CHUNK, "kind": "table", "line_start": 2, "text": "a,b\n1,2\n3,4"}
    assert file_line_of(chunk, "3,4") == 3 and file_line_of(chunk, "a,b") == 1


def test_numbers_must_be_in_the_quote():
    kept, dropped = verify_numbers("cut from 95% to 90%, seven weeks", [{"v": 95.0}, {"v": 90.0}, {"v": 7.0}, {"v": 46.0}])
    assert [n["v"] for n in kept] == [95.0, 90.0, 7.0] and [n["v"] for n in dropped] == [46.0]
    assert numbers_in("11,14,000 and -46%") >= {1114000.0, 46.0}


def test_extractor_drops_invented_quotes_and_numbers(tmp_path, monkeypatch):
    good = FactCandidate(chunk_id="CH-0001", claim="Target cut", quote="target was cut from 95% to 90%", type="changed", date="2026-03-05",
                         actor=None, entities=["K1"], numbers=[FactNumber(v=95, unit="%", label="old"),
                                                               FactNumber(v=99, unit="%", label="invented")], assumption=False)
    bad = FactCandidate(chunk_id="CH-0001", claim="Made up", quote="the client loved it", type="feedback", date=None, actor=None, entities=[],
                        numbers=[], assumption=False)
    monkeypatch.setattr(facts_agent.llm, "call_json", lambda *a, **k: FactsOutput(facts=[good, bad], refused=[]))
    ranks = {"rank": {"email_thread": 4}, "default_rank": 4, "skip_llm_types": []}
    facts, rejected = facts_agent._extract_batch([CHUNK], tmp_path, ranks)
    assert len(facts) == 1 and facts[0]["loc"] == "line 13" and [n["v"] for n in facts[0]["numbers"]] == [95.0]
    assert {r["reason"] for r in rejected} == {"quote not found in chunk", "number 99.0 not in quote (removed)"}


def _ledger(run_dir):
    run_dir.mkdir(parents=True)
    rows = [
        ("F-0001", "proposal", 5, "target 95%"), ("F-0002", "requirements_doc", 1, "target 90%"),
        ("F-0003", "sales_material", 5, "97% compliance"), ("F-0004", "email_thread", 4, "client says 96.6% was packing only"),
    ]
    write_ledger(run_dir, [{"fact_id": i, "file": f"{s}.md", "loc": "line 1", "quote": c, "claim": c, "type": "claim",
                            "source_type": s, "source_rank": r, "date": None, "actor": None, "numbers": [], "entities": [],
                            "assumption": False, "status": "current", "superseded_by": None, "verified_by": "quote_match"}
                           for i, s, r, c in rows])


def test_reconciler_applies_statuses_and_flags_rank_violations(tmp_path, monkeypatch):
    run_dir = tmp_path / "r"
    _ledger(run_dir)
    out = ReconcileOutput(refused=[], conflicts=[
        ConflictItem(topic="PPE target", kind="superseded", fact_ids=["F-0001", "F-0002"], winner="F-0002",
                     losers=["F-0001"], reason="BRD v2 signed later", claim_to_refuse=False),
        ConflictItem(topic="headline", kind="different_method", fact_ids=["F-0003", "F-0004"], winner="F-0004",
                     losers=["F-0003"], reason="sales claim mixes methods", claim_to_refuse=True),
        ConflictItem(topic="bad ranking", kind="conflict", fact_ids=["F-0002", "F-0003"], winner="F-0003",
                     losers=["F-0002"], reason="x", claim_to_refuse=False),
        ConflictItem(topic="ghost", kind="conflict", fact_ids=["F-0002", "F-9999"], winner="F-0002", losers=["F-9999"],
                     reason="x", claim_to_refuse=False),
    ])
    monkeypatch.setattr(reconcile.llm, "call_json", lambda *a, **k: out)
    monkeypatch.setattr(reconcile.llm, "prompt_version", lambda a: "test")
    res = reconcile.run(run_dir)
    by = {f["fact_id"]: f for f in read_ledger(run_dir)}
    assert by["F-0001"]["status"] == "superseded" and by["F-0001"]["superseded_by"] == "F-0002"
    assert by["F-0003"]["status"] == "disputed" and by["F-0003"]["refuse_claim"] is True
    assert [c["needs_human_review"] for c in res["conflicts"]] == [False, False, True]
    assert len(res["dropped_by_verifier"]) == 1                       # unknown fact id
    assert all(c["losers_detail"] and c["reason"] for c in res["conflicts"])  # losing source + reason always kept
    assert json.loads((run_dir / "conflicts.json").read_text(encoding="utf-8"))["conflicts"]
