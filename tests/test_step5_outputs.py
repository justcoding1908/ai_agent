"""A4 timeline / A5 metrics / A6 exposure: the deterministic checks around the LLM, with the LLM stubbed."""
import json

import pytest

from engine.agents import exposure, metrics, timeline
from engine.calc import Calculator
from engine.runio import write_json
from engine.schemas import (CalcRequest, Contributor, ExposureItem, ExposureOutput, Measurement, MetricsOutput,
                            ResultCard, SpineRow, TimelineOutput)


def _fact(i, claim, quote=None, date=None, chunk="CH-1", numbers=(), source_type="email_thread", file="f.md", loc="line 1", verified_by="quote_match", entities=()):
    return {"fact_id": i, "file": file, "loc": loc, "quote": quote or claim, "claim": claim, "type": "context", "date": date,
            "actor": None, "chunk_id": chunk, "source_type": source_type, "source_rank": 4, "status": "current",
            "superseded_by": None, "numbers": [{"v": v, "unit": "", "label": ""} for v in numbers], "entities": list(entities),
            "assumption": False, "verified_by": verified_by}


# ------------------------------------------------------------------ A4
def test_timeline_rows_need_real_facts_dates_and_supported_figures():
    by_id = {"F-1": _fact("F-1", "Target cut from 95% to 90%", date="2026-03-05"),
             "F-2": _fact("F-2", "Other thing happened", date="2026-04-01", chunk="CH-2")}
    out = TimelineOutput(refused=[], rows=[
        SpineRow(date="2026-03-05", event="Target cut from 95% to 90%", type="changed", who_decided=None, why=None, fact_ids=["F-1"], superseded_by_fact=None),
        SpineRow(date="2026-03-05", event="Target cut", type="changed", who_decided=None, why=None, fact_ids=["F-999"], superseded_by_fact=None),
        SpineRow(date="2026-03-05", event="Target cut to 85%", type="changed", who_decided=None, why=None, fact_ids=["F-1"], superseded_by_fact=None),
        SpineRow(date="2099-01-01", event="Other thing happened", type="delivered", who_decided=None, why=None, fact_ids=["F-2"], superseded_by_fact="F-1"),
    ])
    rows, refused = timeline.build_rows(out, by_id)
    assert [r["fact_ids"] for r in rows] == [["F-1"], ["F-2"]]
    assert len(refused) == 2 and any("85" in r["reason"] for r in refused)       # invented figure refused
    assert rows[1]["date"] == "2026-04-01" and rows[1]["date_corrected"]          # date must be a cited fact's date
    assert "SUPERSEDED" in timeline.render(rows, by_id, "2026-04-01")


# ------------------------------------------------------------------ A5
@pytest.fixture
def mlib(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "t.csv").write_text("week,grp,good,seen\n2026-01-05,a,50,100\n2026-01-12,a,60,100\n2026-01-19,a,90,100\n", encoding="utf-8")
    return lib


def _card(**kw):
    base = dict(kpi_id="K9", title="T", definition="Share good over seen", definition_fact_ids=["F-1"], target_text=None,
                target_fact_ids=[], measurements=[], derived=[], status="n/a", status_fact_ids=[], contributors=[],
                conflict_ids=[], claim_status="usable", caveat=None, refusal_reason=None, assumption=False,
                definition_changed=False, definition_change_fact_ids=[])
    return ResultCard(**{**base, **kw})


def _calc_m(role, cid, week):
    args = json.dumps({"file": "t.csv", "num": "good", "den": "seen", "where": {"week": week}})
    return Measurement(role=role, label=role, window_text="w", method_text="m", calc=CalcRequest(fn="ratio_sum", calc_id=cid, args_json=args),
                       cited_fact_id=None, cited_value=None, cited_unit=None)


def test_metrics_cards_run_the_calculator_and_flag_a_value_the_signed_source_does_not_state(tmp_path, mlib):
    by_id = {"F-1": _fact("F-1", "KPI defined"), "F-2": _fact("F-2", "Signed certificate: baseline 50.0% final 90.0%", chunk="CH-2")}
    calc = Calculator(mlib, tmp_path / "run", facts=by_id)
    ok = _card(measurements=[_calc_m("baseline", "C-b", "2026-01-05"), _calc_m("final", "C-f", "2026-01-19")],
               derived=[CalcRequest(fn="difference", calc_id="C-d", args_json=json.dumps({"a": "C-f", "b": "C-b", "unit": " percentage points"}))],
               status="met", status_fact_ids=["F-2"])
    bad = _card(kpi_id="K8", measurements=[_calc_m("final", "C-x", "2026-01-12")], status="not_met", status_fact_ids=["F-2"])  # 60.0 is not in the certificate
    cards, refusals = metrics.build_cards(MetricsOutput(cards=[ok, bad], refused=[]), calc, by_id, {})
    assert cards[0]["measurements"][1]["entry"]["display"] == "90.0%" and cards[0]["derived"][0]["display"] == "40.0 percentage points"
    assert not cards[0]["calc_errors"]
    assert cards[1]["measurements"][0].get("signed_mismatch") and cards[1]["claim_status"] == "usable_with_caveat"
    assert any("does not match the signed source" in r["reason"] for r in refusals)


def test_metrics_refuses_untraceable_figures_in_prose_and_bad_citations(tmp_path, mlib):
    by_id = {"F-1": _fact("F-1", "KPI defined with target 90%", numbers=[90])}
    calc = Calculator(mlib, tmp_path / "run", facts=by_id)
    both = Measurement(role="final", label="x", window_text="w", method_text="m", calc=_calc_m("final", "C-f", "2026-01-19").calc,
                       cited_fact_id="F-1", cited_value=90, cited_unit="%")
    invented = Measurement(role="other", label="y", window_text="w", method_text="m", calc=None, cited_fact_id="F-1", cited_value=97, cited_unit="%")
    card = _card(definition="It rose to 97%", measurements=[both, invented], contributors=[Contributor(text="A campaign raised it by 12 points", fact_ids=["F-1"])])
    cards, refusals = metrics.build_cards(MetricsOutput(cards=[card], refused=[]), calc, by_id, {})
    c = cards[0]
    assert c["definition"] == metrics.REMOVED and c["contributors"] == []         # figures not in any cited source
    assert any("both a calculation and a cited value" in e for e in c["calc_errors"])
    assert any("97" in e and "does not occur" in e for e in c["calc_errors"])


# ------------------------------------------------------------------ A6
def test_pattern_scan_finds_direct_identifiers_in_text_and_image_metadata():
    cfg = exposure.yaml.safe_load(exposure.PATTERNS_PATH.read_text(encoding="utf-8"))
    chunks = [{"chunk_id": "CH-1", "file": "a.md", "kind": "text", "line_start": 10, "text": "x\nMail a.b@corp.example, host 10.1.2.3:8080\nGSTIN 27BBBCBXXXXX1Z5 PO 4500999999"}]
    img = [_fact("F-9", "Visible in the image: camera 10.20.30.27", verified_by="vision", file="p.jpg", loc="image: footer")]
    hits = exposure.scan_patterns(chunks, img, cfg)
    assert "a.b@corp.example" in hits["email_address"]
    assert hits["email_address"]["a.b@corp.example"][0]["loc"] == "line 11"
    assert {"10.1.2.3:8080", "10.20.30.27"} <= set(hits["ip_address"])
    assert "27BBBCBXXXXX1Z5" in hits["tax_id"] and "PO 4500999999" in hits["po_number"]


def _exp_run(tmp_path, items, with_rules=True):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    chunks = [{"chunk_id": "CH-1", "file": "a.md", "kind": "text", "source_type": "email_thread", "line_start": 1, "loc": "lines 1-2", "seq": 1,
               "text": "Acme Works, Unit 7 has 120 cameras. Contact x@acme.example"},
              {"chunk_id": "CH-2", "file": "p.jpg", "kind": "image", "source_type": "image", "line_start": None, "loc": "image", "seq": 1, "text": "",
               "meta": {"has_gps": True, "exif_gps_decimal": {"lat": 1.0, "lon": 2.0}, "exif": {"Make": "CamCo"}}}]
    (run_dir / "chunks.jsonl").write_text("\n".join(json.dumps(c) for c in chunks), encoding="utf-8")
    facts = [_fact("F-1", "Acme Works, Unit 7 has 120 cameras.", file="a.md"),
             _fact("F-2", "Visible in the image (signage): board", verified_by="vision", file="p.jpg", loc="image: top", entities=["image", "signage"])]
    (run_dir / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in facts), encoding="utf-8")
    if with_rules:
        write_json(run_dir / "rules.json", {"rules": [{"rule_id": "R-15.2b", "clause": "15.2(b)", "text": "no location", "test": "t", "category": "location"},
                                                     {"rule_id": "R-15.1", "clause": "15.1", "text": "no name", "test": "t", "category": "identity_name_logo"}],
                                           "parameters": {"permitted_descriptor": "a manufacturer"}})
    return run_dir


def test_exposure_drops_invented_items_and_blocks_images(tmp_path, monkeypatch):
    run_dir = _exp_run(tmp_path, [])
    out = ExposureOutput(refused=[], items=[
        ExposureItem(item="company name", exact_strings=["Acme Works"], fact_ids=["F-1"], risk_type="direct", combined_with=[], rule_ids=["R-15.1", "R-NOPE"], safe_replacement="a manufacturer", action="replace", reason="r"),
        ExposureItem(item="made up", exact_strings=["Zeta Corp"], fact_ids=["F-1"], risk_type="direct", combined_with=[], rule_ids=["R-15.1"], safe_replacement="x", action="drop", reason="r"),
        ExposureItem(item="no evidence", exact_strings=["Acme Works"], fact_ids=["F-404"], risk_type="direct", combined_with=[], rule_ids=[], safe_replacement="x", action="drop", reason="r"),
        ExposureItem(item="size + name", exact_strings=["120 cameras"], fact_ids=["F-1"], risk_type="combination", combined_with=["company name"], rule_ids=["R-15.2b"], safe_replacement="a large plant", action="generalise", reason="r"),
    ])
    monkeypatch.setattr(exposure.llm, "call_json", lambda *a, **k: out)
    monkeypatch.setattr(exposure.llm, "prompt_version", lambda a: "t")
    res = exposure.run(run_dir)
    names = [i["item"] for i in res["items"]]
    assert "company name" in names and "size + name" in names and "made up" not in names and "no evidence" not in names
    assert next(i for i in res["items"] if i["item"] == "company name")["rule_ids"] == ["R-15.1"]       # unknown rule id removed
    assert "email address" in names                                                                       # found by the pattern scan
    assert res["inventory"][0]["verdict"].startswith("BLOCKED") and any("GPS" in r for r in res["inventory"][0]["reasons"])
    rm = json.loads((run_dir / "redaction_map.json").read_text(encoding="utf-8"))
    assert "Acme Works" in rm["forbidden_strings"] and rm["blocked_images"] == ["p.jpg"]
    assert "Acme Works" in (run_dir / "outputs" / "exposure_report.md").read_text(encoding="utf-8")


def test_exposure_fails_closed_without_the_contract_rules(tmp_path):
    run_dir = _exp_run(tmp_path, [], with_rules=False)
    with pytest.raises(FileNotFoundError):
        exposure.run(run_dir)


def test_wording_from_a_public_post_is_flagged_automatically(tmp_path, monkeypatch):
    run_dir = _exp_run(tmp_path, [])
    facts = [_fact("F-1", "Acme Works, Unit 7 has 120 cameras.", file="a.md"),
             _fact("F-7", "Author thanks vendor for telling the uncomfortable number first", quote="who showed us the hard number first",
                   file="post.md", source_type="social_post")]
    (run_dir / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in facts), encoding="utf-8")
    monkeypatch.setattr(exposure.llm, "call_json", lambda *a, **k: ExposureOutput(items=[], refused=[]))
    monkeypatch.setattr(exposure.llm, "prompt_version", lambda a: "t")
    res = exposure.run(run_dir)
    it = next(i for i in res["items"] if i["found_by"] == "public-source rule")
    assert "who showed us the hard number first" in it["exact_strings"] and it["action"] == "drop"
