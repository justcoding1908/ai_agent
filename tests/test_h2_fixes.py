"""H2 review fixes: case-insensitive bans, contract cost amounts, server counts and network names, chat quotes, quote attribution,
ASSUMED labels on the approval sheet, and valid window bounds. Offline."""
import json
from datetime import date

import pytest

from tests.h1 import approve_h1
from engine import verify
from engine.agents import approval, exposure, metrics, writer
from engine.calc import Calculator
from engine.redact import build_replacements, redact
from engine.runio import write_json
from engine.schemas import AItem, ApprovalTextOutput, ChangeLogItem, CalcRequest, ExposureOutput, Measurement, MetricsOutput, ResultCard, WBlock, WItem, WView

import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "config" / "exposure_patterns.yaml").read_text(encoding="utf-8"))


def fact(i, claim, quote=None, source_type="email_thread", type_="context", actor=None, assumption=False, status="current", chunk="CH-1", numbers=(), refuse=False):
    return {"fact_id": i, "file": "f.md", "loc": "line 1", "quote": quote or claim, "claim": claim, "type": type_, "date": None, "actor": actor,
            "chunk_id": chunk, "source_type": source_type, "source_rank": 3, "status": status, "superseded_by": None,
            "numbers": [{"v": v, "unit": "", "label": ""} for v in numbers], "entities": [], "assumption": assumption, "verified_by": "quote_match",
            **({"refuse_claim": True} if refuse else {})}


# ------------------------------------------------------------------ banned and scrubbed wording is matched in any case
def test_weighbridge_is_scrubbed_in_any_form_and_banned_in_any_case():
    out = writer.scrub_jargon("The client's Weighbridge 2 and a second weighbridge and Weighbridge two helped.")
    assert "weighbridge" not in out.lower() and "an additional truck-weighing facility" in out and "a an " not in out
    ctx = verify.Context([fact("F-0001", "x")], [], None, [])
    assert verify.verify_text("The Weighbridge 2 commissioning helped [F-0001].", ctx)[2] == []      # the verifier bans leftovers whatever the case


# ------------------------------------------------------------------ contract cost amounts, server counts, network names
def run_exposure(tmp_path, monkeypatch, facts, text):
    run = tmp_path / "run"
    run.mkdir()
    (run / "chunks.jsonl").write_text(json.dumps({"chunk_id": "CH-1", "file": "f.md", "kind": "text", "source_type": "email_thread", "line_start": 1,
                                                  "loc": "lines 1-1", "seq": 1, "text": text}) + "\n", encoding="utf-8")
    (run / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in facts), encoding="utf-8")
    write_json(run / "rules.json", {"rules": [{"rule_id": "R-14.1-7", "clause": "14.1", "category": "commercial_terms", "text": "t", "test": "t", "kind": "prohibition", "chunk_id": "CH-9", "quote": "q"}],
                                    "parameters": {"permitted_descriptor": "a manufacturer"}})
    seen = {}

    def stub(agent, schema, payload, run_dir, **kw):
        seen.update(payload["already_found"])
        return ExposureOutput(items=[], refused=[])

    monkeypatch.setattr(exposure.llm, "call_json", stub)
    monkeypatch.setattr(exposure.llm, "prompt_version", lambda a: "t")
    res = exposure.run(run)
    return run, res, seen


def test_project_cost_amounts_are_banned_and_rewritten_but_measured_benefit_amounts_are_not(tmp_path, monkeypatch):
    spend = "Project spend to date stands at ₹99.9 L plus AMC: PoC ₹5.5 L."
    saving = "Finance measured detention at ₹11.8 L in June and an estimated ₹3.9 L in September."
    run, res, seen = run_exposure(tmp_path, monkeypatch, [fact("F-0001", spend, type_="commercial"), fact("F-0002", saving, type_="result")], spend + "\n" + saving)
    rm = json.loads((run / "redaction_map.json").read_text(encoding="utf-8"))
    assert {"₹99.9 L", "₹5.5 L"} <= set(rm["forbidden_strings"]) and "₹11.8 L" not in rm["forbidden_strings"]    # cost is banned, the measured benefit is not
    out_repl = build_replacements(rm, stage="output")
    assert redact("against total spend of ₹99.9 L plus AMC", out_repl) == "against total spend of the project cost plus AMC"
    assert redact("fell from ₹11.8 L", out_repl) == "fell from ₹11.8 L"
    # the writer's INPUT redaction is unchanged by items found later (so a cached writer answer stays valid)
    only_later = {"forbidden_strings": ["₹99.9 L"], "items": [{"item": "cost", "exact_strings": ["₹99.9 L"], "safe_replacement": "the project cost", "action": "generalise", "redact_input": False}]}
    assert redact("₹99.9 L", build_replacements(only_later, stage="input")) == "₹99.9 L"
    assert "server_count" not in seen and "network_name" not in seen                                                 # not shown to the model, so its cache key is unchanged


def test_server_counts_and_network_names_are_found_and_rewritten(tmp_path, monkeypatch):
    t = "Processing runs on 3 edge GPU servers in the server room on OT VLAN 70."
    run, res, _ = run_exposure(tmp_path, monkeypatch, [fact("F-0001", t)], t)
    rm = json.loads((run / "redaction_map.json").read_text(encoding="utf-8"))
    assert {"3 edge GPU servers", "OT VLAN 70"} <= set(rm["forbidden_strings"])
    assert redact(t, build_replacements(rm, stage="output")) == "Processing runs on edge servers in the server room on the isolated plant network."


def test_a_sentence_with_a_cost_and_a_public_project_is_rewritten_not_deleted_and_then_passes_the_verifier(tmp_path):
    rm = {"forbidden_strings": ["₹99.9 L", "second weighbridge"], "items": [
        {"item": "contract or project cost amount", "exact_strings": ["₹99.9 L"], "safe_replacement": "the project cost", "action": "generalise", "redact_input": False},
        {"item": "public project", "exact_strings": ["second weighbridge"], "safe_replacement": "new infrastructure", "action": "generalise"}]}
    f = fact("F-0001", "Payback was estimated against total spend of ₹99.9 L", assumption=True)
    view = WView(title="T", silent_question="q", fear_answered="f", blocks=[WBlock(heading=None, kind="paragraphs", items=[
        WItem(label=None, text="Payback was estimated against total spend of ₹99.9 L and the second weighbridge (ASSUMED).", cites=["F-0001"], quote=None, assumption=True)])])
    text = "\n".join(writer.render_view(view, {}, "##", [], {"F-0001"}, build_replacements(rm, stage="output")))
    assert "₹107.7" not in text and "second weighbridge" not in text and "the project cost" in text and "an additional truck-weighing facility" in text
    ctx = verify.Context([f], [], None, rm["forbidden_strings"], banned=[])
    clean, refusals, claims = verify.verify_text(text, ctx)
    assert len(claims) == 1 and not refusals


# ------------------------------------------------------------------ quotes
def test_chat_export_quotes_and_unsupported_role_attributions_are_refused():
    chat = fact("F-0001", "A gang leader said the new version no longer shows the sack alert", quote="naya version mein bori wala alert nahi aa raha", source_type="chat_export")
    walk = fact("F-0002", "Ravi Kumar reported that photo snapshots stopped arguments with gang leaders", actor="Ravi Kumar",
                quote="Two contract gang leaders argued with me. I showed the photo. After that, no argument.", source_type="meeting_transcript")
    survey = fact("F-0003", "A shift in-charge answered: Response time improved because control room calls directly", source_type="survey_responses")
    ctx = verify.Context([chat, walk, survey], [], None, [], banned=[])
    draft = "\n".join([
        'A plant team member remarked, "naya version mein bori wala alert nahi aa raha" [F-0001]',
        'An EHS officer observed, "Two contract gang leaders argued with me. I showed the photo." [F-0002]',
        'A plant team member observed, "Two contract gang leaders argued with me. I showed the photo." [F-0002]',
        'A shift in-charge noted, "Response time improved because control room calls directly" [F-0003]'])
    clean, refusals, claims = verify.verify_text(draft, ctx)
    reasons = " | ".join(r["reason"] for r in refusals)
    assert "chat-group export" in reasons and "attributed to a role the cited fact does not support" in reasons and "'officer'" in reasons
    assert [c["cites"] for c in claims] == [["F-0002"], ["F-0003"]]                       # generic "team member" and the supported "shift in-charge" pass


# ------------------------------------------------------------------ approval sheet
def test_the_change_log_names_removed_estimates_and_keeps_the_media_rows(tmp_path):
    ledger = [fact("F-0001", "Sales deck claimed 2.3 crore savings, an estimate", numbers=[2.3], assumption=True, refuse=True, status="disputed", source_type="sales_material"),
              fact("F-0002", "Approval is sought from Corporate Communications; review at least ten (10) business days", numbers=[10], chunk="CH-9", source_type="contract_clause"),
              fact("F-0003", "Detention fell by an estimated 67%", numbers=[67], assumption=True)]
    run = tmp_path / "run"
    (run / "outputs" / "media").mkdir(parents=True)
    (run / "outputs" / "case_study.md").write_text("# Case study\n", encoding="utf-8")
    (run / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in ledger), encoding="utf-8")
    write_json(run / "claims.json", {"case_study.md": []})
    write_json(run / "calc_log.json", [])
    write_json(run / "conflicts.json", {"conflicts": []})
    write_json(run / "redaction_map.json", {"forbidden_strings": []})
    write_json(run / "outputs" / "media" / "media_manifest.json", [{"file": "m1.html", "title": "Calculator", "label": "Calculator", "cites": ["F-0003"]}])
    rules = {"rules": [{"rule_id": "R", "clause": "15.2(e)", "category": "review_period", "chunk_id": "CH-9"}],
             "parameters": {"permitted_descriptor": "a manufacturer", "review_business_days": 10}}
    a = lambda t, *c: AItem(text=t, cites=list(c))  # noqa: E731
    out = ApprovalTextOutput(subject="Request", recipients=[a("To: Corporate Communications", "F-0002")], opening=[a("Thank you.", "F-0002")], benefits=[a("Good for you.", "F-0002")],
                             ask=[a("Please choose.", "F-0002")], options=[a("[ ] A. Anonymised.", "F-0002")], withdrawal=[a("You may withdraw.", "F-0002")],
                             change_log=[ChangeLogItem(changed="We removed the claim of 2.3 crore savings", why="it was never measured", cites=["F-0001"])], refused=[])
    msg, sheet = approval.assemble(run, out, ledger, rules, date(2026, 3, 2))
    (run / "drafts").mkdir()
    (run / "drafts" / "approval_sheet.md").write_text(sheet, encoding="utf-8")
    approve_h1(run)
    verify.run(run, {"approval_sheet.md": "addressed"})
    final = (run / "outputs" / "approval_sheet.md").read_text(encoding="utf-8")
    assert "We removed the claim of 2.3 crore savings (the removed figure was an estimate, ASSUMED)" in final       # the key change-log row survives
    assert "`m1.html`" in final and "(contains an ASSUMED figure)" in final                                          # and so does the media row


def test_a_removed_claim_built_from_real_measurements_is_not_called_an_estimate(tmp_path):
    """Regression: '74% to 97%' mixed two real measurements; one draft that repeated it was flagged as an estimate, and the change log
    wrongly called the whole removed figure an ASSUMED estimate."""
    ledger = [fact("F-0001", "Summary email claimed compliance rose from 74% to 96.6%", numbers=[74, 96.6], refuse=True, status="disputed"),
              fact("F-0004", "Draft deck: compliance 74% to 97%, to be checked", numbers=[74, 97], assumption=True, refuse=True, status="disputed")]
    by_id = {f["fact_id"]: f for f in ledger}
    with_nums = [by_id[i] for i in ("F-0001", "F-0004")]
    assert not all(f["assumption"] for f in with_nums)                                    # mixed sources: no estimate label
    ctx = verify.Context(ledger, [], {"conflicts": []}, [])
    ok, why, _ = verify.check_sentence("We removed the headline '74% to 97%' because it mixed methods [F-0001, F-0004].", ctx, allow_refused=True, check_names=False)
    assert ok, why                                                                         # naming a removed claim needs no ASSUMED tag


# ------------------------------------------------------------------ window bounds
def test_a_window_whose_start_is_not_a_value_of_its_column_is_flagged_and_its_figure_is_not_citable(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "w.csv").write_text("week_start,v\n2026-08-31,10\n2026-09-07,20\n2026-09-14,30\n2026-09-21,40\n", encoding="utf-8")
    by_id = {"F-0001": fact("F-0001", "Definition")}
    calc = Calculator(lib, tmp_path / "run", facts=by_id)

    def card(lo):
        args = {"file": "w.csv", "col": "v", "where": {"week_start": {"between": [lo, "2026-09-21"]}}}
        m = Measurement(role="other", label="Latest 4 weeks", window_text="w", method_text="m", cited_fact_id=None, cited_value=None, cited_unit=None,
                        calc=CalcRequest(fn="mean_window", calc_id="C-" + lo[-2:], args_json=json.dumps(args)))
        return ResultCard(kpi_id="K", title="t", definition="d", definition_fact_ids=["F-0001"], target_text=None, target_fact_ids=[], measurements=[m], derived=[], status="n/a",
                          status_fact_ids=[], contributors=[], conflict_ids=[], claim_status="usable", caveat=None, refusal_reason=None, assumption=False,
                          definition_changed=False, definition_change_fact_ids=[])

    (cards, _) = metrics.build_cards(MetricsOutput(cards=[card("2026-09-01"), card("2026-08-31")], refused=[]), calc, by_id, {})
    bad, good = cards
    assert any("'2026-09-01' is not a value of 'week_start'" in e for e in bad["calc_errors"]) and "C-01" in bad["unusable_calcs"]
    assert bad["claim_status"] == "usable_with_caveat" and good["calc_errors"] == [] and good["unusable_calcs"] == []   # a real week start is fine


def test_two_tagged_sentences_in_a_row_keep_their_own_citations_and_verifying_twice_changes_nothing():
    ctx = verify.Context([fact("F-0001", "Walks were done twice daily"), fact("F-0002", "Cameras covered the conveyors")], [], None, [], banned=[])
    draft = "Safety checks were done twice daily. [F-0001] Cameras covered the conveyors. [F-0002]"
    once, ref, claims = verify.verify_text(draft, ctx)
    assert not ref and len(claims) == 2 and once.count("<!-- cites") == 2
    twice, ref2, claims2 = verify.verify_text(once, ctx)
    assert twice == once and not ref2 and len(claims2) == 2
