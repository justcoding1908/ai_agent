"""T1 refuse a claim (+ the other verifier rules). Synthetic ledger; the sentence 'PPE rose from 74% to 97%' is injected."""
import json

import pytest

from tests.h1 import approve_h1
from engine import verify
from engine.runio import write_json


def fact(i, claim, numbers=(), status="current", superseded_by=None, refuse=False, assumption=False, source_type="requirements_doc"):
    return {"fact_id": i, "file": "f.md", "loc": "line 1", "quote": claim, "claim": claim, "type": "result", "date": None,
            "actor": None, "chunk_id": "CH-1", "source_type": source_type, "source_rank": 1, "status": status,
            "superseded_by": superseded_by, "numbers": [{"v": v, "unit": "", "label": ""} for v in numbers],
            "entities": [], "assumption": assumption, "verified_by": "quote_match", **({"refuse_claim": True} if refuse else {})}


LEDGER = [
    fact("F-0001", "BRD v2 K1: PPE compliance on pilot cameras was 68.9% at baseline and 91.1% in the last four weeks", [68.9, 91.1, 4]),
    fact("F-0002", "Sales email: PPE compliance went from 74% to 97%, a 31% improvement", [74, 97, 31], status="disputed", superseded_by="F-0001", refuse=True, source_type="sales_material"),
    fact("F-0003", "September detention is an estimate of 3.9 lakh", [3.9], assumption=True),
    fact("F-0004", "Proposal target was 95%", [95], status="superseded", superseded_by="F-0001", source_type="proposal"),
    fact("F-0005", "A shift in-charge noted a change after the photo and said: I showed the photo. After that, no argument.", [], source_type="meeting_transcript"),
]
CALCS = [{"calc_id": "C-K1-final", "display": "91.1%", "result": 91.08}]
CONFLICTS = {"conflicts": [{"conflict_id": "X-001", "kind": "different_method", "topic": "Pilot PPE compliance outcome and sales claims",
                            "losers": ["F-0002"], "winner": "F-0001", "claim_to_refuse": True,
                            "reason": "BRD v2 signed K1 definition (pilot cameras, weeks 1-2 to last 4 weeks) wins; the sales pair mixes a manual walk score with one week of one area"}]}


@pytest.fixture
def ctx():
    return verify.Context(LEDGER, CALCS, CONFLICTS, ["Northwind", "Lumen", "10.20.4.15"])


def check(ctx, text, **kw):
    clean, refusals, claims = verify.verify_text(text, ctx, **kw)
    return clean, refusals, claims


def test_t1_injected_74_to_97_is_removed_and_the_log_names_the_brd_rule(ctx):
    draft = "PPE compliance rose from 74% to 97% [F-0002].\nPPE compliance on pilot cameras reached 91.1% [C-K1-final]."
    clean, refusals, claims = check(ctx, draft)
    assert "74%" not in clean and "97%" not in clean
    assert "91.1%" in clean and len(claims) == 1
    assert len(refusals) == 1 and "X-001" in refusals[0]["reason"] and "BRD v2" in refusals[0]["reason"] and "K1" in refusals[0]["reason"]


def test_t1_the_refused_claim_is_caught_even_without_a_citation_or_with_a_borrowed_one(ctx):
    for sentence in ("PPE compliance rose from 74% to 97%.", "PPE compliance rose from 74% to 97% [F-0001]."):
        clean, refusals, _ = check(ctx, sentence)
        assert clean.strip() == "" and "refused claim" in refusals[0]["reason"] and "BRD" in refusals[0]["reason"]


def test_uncited_unknown_and_unsupported_numbers_are_removed(ctx):
    draft = "\n".join(["It went well.", "It went well [F-9999].", "The baseline was 70% [F-0001].", "The baseline was 68.9% [F-0001]."])
    clean, refusals, claims = check(ctx, draft)
    assert [c["text"] for c in claims] == ["The baseline was 68.9%."]
    reasons = " | ".join(r["reason"] for r in refusals)
    assert "no ledger citation" in reasons and "do not exist" in reasons and "numbers not found" in reasons


def test_identifying_strings_are_removed_from_publishable_text_but_not_from_text_addressed_to_the_client(ctx):
    s = "The Lumen pilot reached 91.1% [C-K1-final]."
    assert check(ctx, s)[0].strip() == "" and "forbids" in check(ctx, s)[1][0]["reason"]
    assert "Lumen" in check(ctx, s, profile="addressed")[0]
    # a refused claim may be NAMED in the change log addressed to the client
    assert check(ctx, "We removed the claim that PPE rose from 74% to 97% [F-0002].", profile="addressed")[2]


def test_estimates_must_be_labelled_assumed(ctx):
    assert check(ctx, "September detention is 3.9 lakh [F-0003].")[0].strip() == ""
    assert check(ctx, "September detention is 3.9 lakh (ASSUMED, an estimate) [F-0003].")[2]


def test_superseded_facts_need_their_replacement_cited_alongside(ctx):
    assert check(ctx, "The proposal target was 95% [F-0004].")[0].strip() == ""
    assert check(ctx, "The proposal target was 95% and the signed target replaced it [F-0004, F-0001].")[2]


def test_structure_is_preserved_and_citations_become_hidden_comments(ctx):
    draft = "# Headline\n\n- Pilot cameras reached 91.1% [C-K1-final].\n\n| Metric | Value |\n|---|---|\n| K1 final | 91.1% [C-K1-final] |\n"
    clean, refusals, claims = check(ctx, draft)
    assert clean.startswith("# Headline") and "- Pilot cameras reached 91.1%. <!-- cites: C-K1-final -->" in clean
    assert "| Metric | Value |\n|---|---|\n| K1 final | 91.1% <!-- cites: C-K1-final --> |" in clean   # header row kept as structure
    assert refusals == []


def test_run_writes_outputs_refusal_log_and_hashes(tmp_path):
    run = tmp_path / "r"
    (run / "drafts").mkdir(parents=True)
    (run / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in LEDGER), encoding="utf-8")
    write_json(run / "calc_log.json", CALCS)
    write_json(run / "conflicts.json", CONFLICTS)
    write_json(run / "redaction_map.json", {"forbidden_strings": ["Northwind"]})
    (run / "drafts" / "case_study.md").write_text("PPE rose from 74% to 97% [F-0002].\nReached 91.1% [C-K1-final].\n", encoding="utf-8")
    approve_h1(run)
    res = verify.run(run)
    assert (run / "outputs" / "case_study.md").read_text(encoding="utf-8").count("91.1%") == 1
    assert res["removed"] == 1 and json.loads((run / "refusal_log.json").read_text(encoding="utf-8"))[0]["stage"] == "verifier:case_study.md"
    assert json.loads((run / "verified.json").read_text(encoding="utf-8"))["case_study.md"] == verify.sha256_file(run / "outputs" / "case_study.md")


def test_verifying_verified_text_again_changes_nothing(ctx):
    draft = ("# Headline\n\n- Pilot cameras reached 91.1% [C-K1-final]. The baseline was 68.9% [F-0001].\n\n"
             "| Metric | Value |\n|---|---|\n| K1 final | 91.1% [C-K1-final] |\n")
    once, r1, _ = check(ctx, draft)
    twice, r2, _ = check(ctx, once)
    assert once == twice and r1 == r2 == []
    assert once.count("<!-- cites: C-K1-final -->") == 2 and "<!-- cites: F-0001 -->" in once


def test_code_spans_are_references_not_claims(ctx):
    s = "Pilot cameras reached 91.1% (source: `2026-09-18_notes.txt:24`, `C-K1-final`) [C-K1-final]."
    assert check(ctx, s)[2]
    assert not check(ctx, "Pilot cameras reached 91.1% and 24 sites [C-K1-final].")[2]


def test_quoted_passages_are_not_split_and_assumed_labels_stay_in_their_sentence(ctx):
    s = ("The in-charge noted a change. “I showed the photo. After that, no argument.” [F-0005]\n"
         "September detention is 3.9 lakh (ASSUMED). [F-0003]")
    clean, refusals, claims = check(ctx, s)
    assert refusals == [] and len(claims) == 2
    assert "“I showed the photo. After that, no argument.”" in claims[0]["text"]
