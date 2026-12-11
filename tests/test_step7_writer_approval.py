"""A7 writer and A9 approval packager with the LLM stubbed: redaction before writing, verbatim quotes, exact annex text,
business-day reply date, and the whole drafts -> verifier -> approval sheet path."""
import json
from datetime import date

import pytest

from tests.h1 import approve_h1
from engine import verify
from engine.agents import approval, writer
from engine.runio import write_json
from engine.schemas import (AItem, ApprovalTextOutput, ChangeLogItem, WBlock, WItem, WriterOutput, WView)


def fact(i, claim, quote=None, chunk="CH-1", numbers=(), status="current", refuse=False, source_type="email_thread", file="f.md", assumption=False):
    return {"fact_id": i, "file": file, "loc": "line 3", "quote": quote or claim, "claim": claim, "type": "result", "date": None,
            "actor": None, "chunk_id": chunk, "source_type": source_type, "source_rank": 4, "status": status, "superseded_by": None,
            "numbers": [{"v": v, "unit": "", "label": ""} for v in numbers], "entities": [], "assumption": assumption,
            "verified_by": "quote_match", **({"refuse_claim": True} if refuse else {})}


LEDGER = [
    fact("F-0001", "Pilot PPE compliance reached 91.1% in the last four weeks", numbers=[91.1, 4]),
    fact("F-0002", "Acme Works piloted the system and said: it made the unseen visible", quote="it made the unseen visible"),
    fact("F-0003", "The head of safety said privately not to rush the publication"),
    fact("F-0004", "Sales claimed PPE rose from 74% to 97%", numbers=[74, 97], refuse=True, source_type="sales_material"),
    fact("F-0005", "Approval may be withdrawn by written notice; new use stops within thirty (30) days", chunk="CH-9", numbers=[30], source_type="contract_clause"),
    fact("F-0006", "Review at least ten (10) business days before first use", chunk="CH-9", numbers=[10], source_type="contract_clause"),
]
RULES = {"rules": [{"rule_id": "R-15.2e", "clause": "15.2(e)", "category": "review_period", "chunk_id": "CH-9"}],
         "parameters": {"permitted_descriptor": "an Indian manufacturer", "review_business_days": 10, "withdrawal_notice_days": 30}}
CARDS = [{"kpi_id": "K1", "title": "PPE compliance", "definition": "share wearing both", "target_text": "90 percent", "definition_fact_ids": ["F-0001"], "target_fact_ids": [], "status_fact_ids": [], "status": "met", "claim_status": "usable",
          "measurements": [{"role": "final", "label": "last 4 weeks", "calc_id": "C-K1-final", "entry": {"display": "91.1%"}, "cited_fact_id": None, "cited": None},
                           {"role": "final", "label": "bad", "calc_id": "C-K3", "entry": {"display": "4.2 min"}, "cited_fact_id": None, "cited": None,
                            "signed_mismatch": {"fact_id": "F-0001", "numbers": [4.9]}}],
          "derived": [], "caveat": None, "assumption": False, "contributors": [{"text": "toolbox talks", "fact_ids": ["F-0001"]}]},
         {"kpi_id": "R1", "title": "Refused sales claim", "definition": "", "target_text": None, "definition_fact_ids": [], "target_fact_ids": [], "status_fact_ids": [], "status": "n/a", "claim_status": "refused", "measurements": [],
          "derived": [], "caveat": None, "assumption": False, "contributors": []}]
CALCS = [{"calc_id": "C-K1-final", "display": "91.1%", "derivation": "d", "file": None, "rows_used": 1, "fn": "ratio_sum"}]
CONFLICTS = {"conflicts": [{"conflict_id": "X-001", "kind": "different_method", "topic": "PPE sales claim", "losers": ["F-0004"], "winner": "F-0001",
                            "claim_to_refuse": True, "reason": "mixes methods"}]}


@pytest.fixture
def run(tmp_path):
    d = tmp_path / "r"
    (d / "outputs").mkdir(parents=True)
    (d / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in LEDGER), encoding="utf-8")
    write_json(d / "rules.json", RULES)
    write_json(d / "results_cards.json", CARDS)
    write_json(d / "calc_log.json", CALCS)
    write_json(d / "conflicts.json", CONFLICTS)
    write_json(d / "redaction_map.json", {"forbidden_strings": ["Acme Works"], "items": [
        {"item": "company name", "exact_strings": ["Acme Works"], "safe_replacement": "an Indian manufacturer", "action": "replace"}]})
    approve_h1(d)
    return d


def test_writer_payload_is_redacted_and_excludes_private_refused_and_mismatched_items(run):
    payload, quotes = writer.build_payload(run)
    ids = {f["fact_id"] for f in payload["facts"]}
    assert ids == {"F-0001", "F-0002", "F-0006"}                  # private and refused facts never reach the writer
    blob = json.dumps(payload)
    assert "Acme" not in blob and "an Indian manufacturer piloted" in blob   # the name is replaced before the LLM sees it
    assert [c["calc_id"] for c in payload["calcs"]] == ["C-K1-final"]        # the calc that missed the signed figure is withheld
    assert payload["refused_topics"] == ["Refused sales claim"]


def view(*items, kind="paragraphs"):
    return WView(title="T", silent_question="q", fear_answered="f", blocks=[WBlock(heading="H", kind=kind, items=list(items))])


def item(text, cites, quote=None, label=None, assumption=False):
    return WItem(label=label, text=text, cites=cites, quote=quote, assumption=assumption)


def test_quotes_must_be_verbatim_and_estimates_get_labelled(run):
    _, quotes = writer.build_payload(run)
    rejected = []
    v = view(item("A person said", ["F-0002"], quote="it made the unseen visible"),
             item("Another said", ["F-0002"], quote="it made everything better"),
             item("Detention fell", ["F-0001"], assumption=True))
    text = "\n".join(writer.render_view(v, quotes, "##", rejected))
    assert "“it made the unseen visible”" in text and "everything better" not in text
    assert "(ASSUMED)" in text and len(rejected) == 1
    table = "\n".join(writer.render_view(view(item("Evidence", ["F-0001"], label="Data"), kind="table"), quotes, "##", []))
    assert "| Item | Evidence |" in table and "| Data | Evidence [F-0001] |" in table


def stub_writer_output():
    good = view(item("Pilot compliance reached 91.1% on the pilot cameras.", ["C-K1-final"]),
                item("The team said", ["F-0002"], quote="it made the unseen visible"),
                item("Compliance rose from 74% to 97%.", ["F-0001"]),                # a refused claim smuggled in
                item("It saved 5 crore.", ["F-0001"]))                              # number not in the cited fact
    return WriterOutput(gatekeeper=good, user=good, buyer=good, champion=good, refused=[])


def stub_approval_output():
    c = lambda text, cites: AItem(text=text, cites=cites)  # noqa: E731
    return ApprovalTextOutput(
        subject="Request to publish an anonymised case study", recipients=[c("To: Corporate Communications", ["F-0006"])],
        opening=[c("Thank you for the pilot results of 91.1%.", ["F-0001"])], benefits=[c("Your team's own actions are credited first.", ["F-0001"])],
        ask=[c("We ask you to choose one option.", ["F-0006"])],
        options=[c("[ ] A. Anonymised, described only as an Indian manufacturer (default).", ["F-0006"])],
        withdrawal=[c("You may withdraw by written notice; new use then stops within 30 days.", ["F-0005"])],
        change_log=[ChangeLogItem(changed="We removed the claim that PPE rose from 74% to 97%", why="it mixed two measurement methods", cites=["F-0004"])],
        refused=[])


def test_drafts_pass_through_the_verifier_into_a_valid_approval_sheet(run, monkeypatch):
    monkeypatch.setattr(writer.llm, "call_json", lambda *a, **k: stub_writer_output())
    monkeypatch.setattr(writer.llm, "prompt_version", lambda a: "t")
    writer.run(run)
    verify.run(run)
    case = (run / "outputs" / "case_study.md").read_text(encoding="utf-8")
    assert "91.1%" in case and "unseen visible" in case
    assert "74%" not in case and "5 crore" not in case                          # refused claim and unsupported figure removed
    assert "Acme" not in case

    monkeypatch.setattr(approval.llm, "call_json", lambda *a, **k: stub_approval_output())
    monkeypatch.setattr(approval.llm, "prompt_version", lambda a: "t")
    approval.run(run, today=date(2026, 3, 2))                                    # a Monday
    verify.run(run, {"approval_message.md": "addressed", "approval_sheet.md": "addressed"})
    sheet = (run / "outputs" / "approval_sheet.md").read_text(encoding="utf-8")
    msg = (run / "outputs" / "approval_message.md").read_text(encoding="utf-8")
    assert "Please reply by 2026-03-16" in msg and "Please reply by 2026-03-16" in sheet     # 10 business days after Mon 2 Mar
    assert "Annex A" in sheet and "91.1%" in sheet and "unseen visible" in sheet            # exact verified text is embedded
    assert "We removed the claim that PPE rose from 74% to 97%" in sheet                    # the change log may name it
    assert "| Pilot compliance reached 91.1% on the pilot cameras." in sheet                 # numbers table row
    assert any(r["stage"].startswith("verifier") for r in json.loads((run / "refusal_log.json").read_text(encoding="utf-8")))
    # the embedded text is byte-identical to the verified case study (what is approved is what is published)
    body = case.split("\n", 1)[1].strip().splitlines()[0]
    assert body.lstrip("#").strip() in sheet


def test_reply_date_fails_closed_when_the_contract_gives_no_review_period(run):
    verify.run(run)  # no drafts: just writes claims.json
    (run / "outputs" / "case_study.md").write_text("# x\n", encoding="utf-8")
    rules = {**RULES, "parameters": {**RULES["parameters"], "review_business_days": None}}
    with pytest.raises(ValueError, match="review period"):
        approval.assemble(run, stub_approval_output(), [fact("F-0001", "x")], rules, date(2026, 3, 2))


def test_inline_citations_become_tags_kept_with_their_own_sentence(run):
    payload, quotes = writer.build_payload(run)
    valid = set(quotes) | {"C-K1-final"}
    text, extra, used = writer.normalize_citations(
        "Compliance reached 91.1% (F-0001, K1, C-K1-final). The team spoke (F-9999) [F-0002].", ["F-0006", "F-0001"], valid)
    assert text == "Compliance reached 91.1% [F-0001, C-K1-final]. The team spoke [F-0002]."   # unknown ids and labels dropped, kept in place
    assert extra == ["F-0006"] and used == ["F-0001", "C-K1-final", "F-0002", "F-0006"]
