"""Review fixes: a change needs a cited baseline; no citation markup in the exported pack; at most one short client quote per version;
credit and 'what still lags' checks; spelled-out numbers in exposure; qualitative sentences need no ASSUMED label; one spelling per
approver. Offline."""
import json
from pathlib import Path

import pytest
import yaml

from engine import gates, numwords, verify
from engine.agents import exposure, metrics, writer
from engine.calc import Calculator
from engine.runio import write_json
from engine.schemas import CalcRequest, Measurement, MetricsOutput, ResultCard, WBlock, WItem, WView
from tests.h1 import approve_h1

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "config" / "exposure_patterns.yaml").read_text(encoding="utf-8"))


def fact(i, claim, quote=None, source_type="email_thread", assumption=False, actor=None):
    return {"fact_id": i, "file": "f.md", "loc": "line 1", "quote": quote or claim, "claim": claim, "type": "context", "date": None, "actor": actor,
            "chunk_id": "CH-1", "source_type": source_type, "source_rank": 3, "status": "current", "superseded_by": None, "numbers": [],
            "entities": [], "assumption": assumption, "verified_by": "quote_match"}


# ------------------------------------------------------------------ 1. a change value needs a cited baseline
def _card(base_role):
    def meas(role, cid, lo, hi):
        args = {"file": "t.csv", "col": "v", "where": {"d": {"between": [lo, hi]}}}
        return Measurement(role=role, label=f"{cid} window", window_text="w", method_text="m", cited_fact_id=None, cited_value=None, cited_unit=None,
                           calc=CalcRequest(fn="mean_window", calc_id=cid, args_json=json.dumps(args)))
    return ResultCard(kpi_id="K", title="t", definition="d", definition_fact_ids=["F-0001"], target_text=None, target_fact_ids=[],
                      measurements=[meas(base_role, "C-base", "2026-01-01", "2026-01-02"), meas("final", "C-final", "2026-01-03", "2026-01-04")],
                      derived=[CalcRequest(fn="difference", calc_id="C-chg", args_json=json.dumps({"a": "C-final", "b": "C-base", "decimals": 1, "unit": " points"}))],
                      status="n/a", status_fact_ids=[], contributors=[], conflict_ids=[], claim_status="usable", caveat=None, refusal_reason=None,
                      assumption=False, definition_changed=False, definition_change_fact_ids=[])


@pytest.fixture
def table(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "t.csv").write_text("d,v\n2026-01-01,20\n2026-01-02,20\n2026-01-03,10\n2026-01-04,10\n", encoding="utf-8")
    return Calculator(lib, tmp_path / "run", facts={"F-0001": fact("F-0001", "definition")})


def test_no_change_value_is_shown_without_a_baseline_measurement(table):
    by_id = {"F-0001": fact("F-0001", "definition")}
    (with_base,), _ = metrics.build_cards(MetricsOutput(cards=[_card("baseline")], refused=[]), table, by_id, {})
    assert [d["calc_id"] for d in with_base["derived"]] == ["C-chg"] and with_base["derived"][0]["display"] == "-10.0 points"
    (no_base,), _ = metrics.build_cards(MetricsOutput(cards=[_card("other")], refused=[]), table, by_id, {})       # the baseline is only context
    assert no_base["derived"] == [] and "C-chg" in no_base["unusable_calcs"]
    note = next(w for w in no_base["working_notes"] if w["calc_id"] == "C-chg")
    assert "no cited baseline" in note["why"]


# ------------------------------------------------------------------ 2. no citation markup in the exported pack
def test_exported_markdown_has_no_citation_markup_but_keeps_the_numbers_table_sources(tmp_path):
    run = tmp_path / "run"
    (run / "outputs" / "media").mkdir(parents=True)
    (run / "drafts").mkdir()
    for name in ("story_spine", "results_sheet", "exposure_report"):
        (run / "outputs" / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    body = "Pilot reached 91.1%. <!-- cites: F-0001, C-K1-final --> Second sentence. <!-- cites: F-0001 -->\n"
    table = "| Statement | Source |\n|---|---|\n| Pilot reached 91.1%. | `f.md:3`, calculation `C-K1-final` |\n"
    (run / "outputs" / "case_study.md").write_text("# Case study\n\n" + body, encoding="utf-8")
    (run / "outputs" / "approval_message.md").write_text("Hello. <!-- cites: F-0001 -->\n", encoding="utf-8")
    (run / "outputs" / "approval_sheet.md").write_text("# Sheet\n\n## Annex A\n\n" + body + "\n" + table, encoding="utf-8")
    for i in range(3):
        (run / "outputs" / "media" / f"m{i}.html").write_text(f"<p>{i}</p>", encoding="utf-8")
    write_json(run / "verified.json", {n: verify.sha256_file(run / "outputs" / n) for n in ("case_study.md", "approval_message.md", "approval_sheet.md")})
    approve_h1(run)
    gates.record_decision(run, "H2", "approve", "Account Owner")
    dest = gates.export(run, tmp_path / "outbox")
    for md in dest.glob("*.md"):
        text = md.read_text(encoding="utf-8")
        assert "<!--" not in text and "cites:" not in text and "[F-" not in text, md.name
    sheet = (dest / "approval_sheet.md").read_text(encoding="utf-8")
    assert "calculation `C-K1-final`" in sheet and "`f.md:3`" in sheet                          # the numbers table keeps its sources
    case = (dest / "case_study.md").read_text(encoding="utf-8").split("\n", 2)[2].strip()
    assert case in sheet                                                                         # Annex A is byte-identical to the delivered case study
    manifest = json.loads((dest / "export_manifest.json").read_text(encoding="utf-8"))
    assert manifest["delivered"]["outputs/case_study.md"] == gates._sha(dest / "case_study.md") != manifest["files"]["outputs/case_study.md"]
    assert (run / "outputs" / "case_study.md").read_text(encoding="utf-8").count("<!-- cites") == 2   # the approved file keeps them for the app


# ------------------------------------------------------------------ 3. at most one short client quote per version
QUOTES = {"F-0001": "Response time improved because control room calls directly now",
          "F-0002": "We check the helmets ourselves before the shift starts every single day now",
          "F-0003": " ".join(f"word{i}" for i in range(25))}


def _view(*items):
    return WView(title="T", silent_question="q", fear_answered="f", blocks=[WBlock(heading=None, kind="paragraphs", items=list(items))])


def test_a_version_keeps_one_short_quote_and_the_rest_is_our_own_words():
    def it(text, cite, quote=None):
        return WItem(label=None, text=text, cites=[cite], quote=quote, assumption=False)
    view = _view(it("Response got faster.", "F-0001", QUOTES["F-0001"]),                         # kept: first and short
                 it("Crews now check themselves.", "F-0002", QUOTES["F-0002"]),                   # left out: quota used (own words stay)
                 it("A long answer.", "F-0003", QUOTES["F-0003"]),                                # left out: 25 words
                 it(f"A supervisor said, “{QUOTES['F-0002']}”.", "F-0002"))             # inline quote over quota: item removed
    rejected: list = []
    text = "\n".join(writer.render_view(view, QUOTES, "##", rejected, set(QUOTES)))
    assert text.count("“") == 1 and QUOTES["F-0001"] in text
    assert "Crews now check themselves." in text and "A long answer." in text and "A supervisor said" not in text
    assert sum("client quote limit" in r["reason"] for r in rejected) == 3


def test_the_verifier_refuses_a_long_quotation():
    ctx = verify.Context([fact("F-0003", "x", quote=QUOTES["F-0003"])], [], None, [], banned=[])
    long_q = f"A supervisor said “{QUOTES['F-0003']}” [F-0003]"
    ok, why, _ = verify.check_sentence(long_q, ctx)
    assert not ok and "never quoted at length" in why


# ------------------------------------------------------------------ 4 and 7. view checks
def test_view_checks_flag_missing_credit_and_a_user_version_that_hides_what_still_lags():
    checks = yaml.safe_load((ROOT / "config" / "writer.yaml").read_text(encoding="utf-8"))["view_checks"]
    texts = {"buyer": "Detention fell, with the vendor's queue view.", "champion": "Gate turnaround fell: an additional truck-weighing facility and dispatch slots helped.",
             "user": "A normal day went well.", "gatekeeper": "Nothing about gates."}
    failed = writer.view_check_failures(texts, checks)
    assert [f["item"] for f in failed] == ["buyer version", "user version"]
    assert "dispatch slot" in failed[0]["reason"] and "night shift" in failed[1]["reason"]
    texts["buyer"] += " Credit goes mainly to an additional truck-weighing facility and dispatch slots."
    texts["user"] += " Night shift still lags."
    assert writer.view_check_failures(texts, checks) == []


# ------------------------------------------------------------------ 6. spelled-out numbers in exposure
def test_exposure_finds_distances_and_counts_given_in_words_as_well_as_digits():
    chunk = {"chunk_id": "CH-1", "file": "a.md", "kind": "text", "line_start": 1,
             "text": "Their plant is thirty kilometres away.\nWe have one hundred and twenty cameras live.\nThe depot is Twenty-five km off; 12 km too; 120 cameras."}
    hits = exposure.scan_patterns([chunk], [], CFG)
    distances = set(hits["distance_to_landmark"]) | set(hits["distance_words"])       # words are matched after the model pass (post_llm)
    counts = set(hits["equipment_count"]) | set(hits["equipment_count_words"])
    assert {"thirty kilometres", "Twenty-five km", "12 km"} <= distances
    assert {"one hundred and twenty cameras", "120 cameras"} <= counts
    assert hits["distance_words"]["thirty kilometres"][0]["loc"] == "line 1"
    post = {p["type"] for p in CFG["patterns"] if p.get("post_llm")}
    assert {"equipment_count_words", "distance_words"} <= post                         # so the model's input (and its cache) does not change


def test_number_words_parse():
    assert [numwords.words_to_number(x) for x in ("forty", "one hundred and forty-six", "Twenty-five", "two thousand five hundred", "146", "banana")] == [40, 146, 25, 2500, 146, None]


# ------------------------------------------------------------------ qualitative sentences need no ASSUMED label; figures do
def test_a_sentence_without_a_figure_that_cites_an_estimate_needs_no_assumed_label():
    ctx = verify.Context([fact("F-0001", "Night shift is weaker than day shift, roughly", assumption=True)], [], None, [], banned=[])
    assert verify.check_sentence("Night shift compliance is still weaker than day shift. [F-0001]", ctx)[0] is True
    f = fact("F-0002", "Savings were about 8 lakh", assumption=True)
    f["numbers"] = [{"v": 8, "unit": "lakh", "label": ""}]
    ctx2 = verify.Context([f], [], None, [], banned=[])
    ok, why, _ = verify.check_sentence("Savings were about 8 lakh. [F-0002]", ctx2)
    assert not ok and "ASSUMED" in why
    assert verify.check_sentence("Savings were about 8 lakh (ASSUMED). [F-0002]", ctx2)[0] is True


# ------------------------------------------------------------------ 8. one spelling per approver
def test_approver_names_have_one_spelling(tmp_path):
    run = tmp_path / "run"
    approve_h1(run, "Alex")
    gates.record_decision(run, "H1", "approve", "alex")
    gates.record_decision(run, "H1", "approve", "  ALEX ")
    assert {r["approver"] for r in gates.records(run)} == {"Alex"}
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "approvals.jsonl").write_text(json.dumps({"gate": "H1", "decision": "approve", "approver": "Alex"}) + "\n"
                                         + json.dumps({"gate": "H1", "decision": "approve", "approver": "alex"}) + "\n", encoding="utf-8")
    assert {r["approver"] for r in gates.normalised_records(raw)} == {"Alex"}                # an old log reads consistently, unchanged on disk
    assert "alex" in (raw / "approvals.jsonl").read_text(encoding="utf-8")


# ------------------------------------------------------------------ 5. gate steps: oracle on the raw table (tests only)
LIB = ROOT / "library"


@pytest.mark.skipif(not list(LIB.glob("**/gate_truck_turnaround_daily.csv")), reason="library not on this machine")
def test_oracle_gate_steps_from_the_raw_series(tmp_path):
    calc = Calculator(next(LIB.glob("**/gate_truck_turnaround_daily.csv")).parent, tmp_path)
    anpr = {"source": "CamSys gate analytics (ANPR in/out)"}
    step = lambda cid, lo, hi: calc.mean_window(cid, "gate_truck_turnaround_daily.csv", "avg_turnaround_min", where={**anpr, "date": {"between": [lo, hi]}})["display"]  # noqa: E731
    assert step("C-s1", "2026-08-03", "2026-08-17").startswith("88.5")
    assert step("C-s2", "2026-08-18", "2026-08-24").startswith("82.8")
    assert step("C-s3", "2026-08-25", "2026-09-30").startswith("67.6")


# ------------------------------------------------------------------ a mean is the plain mean unless a cited definition says weighted
def test_a_weight_the_model_added_on_its_own_is_dropped_unless_the_definition_says_weighted(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "t.csv").write_text("d,v,n\n2026-01-01,10,1\n2026-01-02,20,9\n", encoding="utf-8")

    def req(weight):
        return CalcRequest(fn="mean_window", calc_id="C-m", args_json=json.dumps({"file": "t.csv", "col": "v", "weight": weight}))

    errors: list[str] = []
    plain = metrics.plain_mean(req("n"), False, errors)
    assert json.loads(plain.args_json)["weight"] is None and "dropped" in errors[0]
    assert Calculator(lib, tmp_path / "r").mean_window("C-m", **{k: v for k, v in json.loads(plain.args_json).items() if k in ("file", "col", "weight")})["display"].startswith("15")
    assert json.loads(metrics.plain_mean(req("n"), True, [] ).args_json)["weight"] == "n"            # a weighted definition keeps the weight


def test_a_change_built_from_cited_baselines_through_an_average_is_kept(tmp_path):
    def cited(role, value):
        return Measurement(role=role, label=f"{role} {value}", window_text="w", method_text="m", cited_fact_id="F-0169", cited_value=value, cited_unit="lakh", calc=None)
    fact169 = fact("F-0169", "Jun 11.8 lakh, Jul 12.4 lakh, Sep 3.9 lakh, reduction 8.2 lakh")
    card = ResultCard(kpi_id="D", title="t", definition="d", definition_fact_ids=["F-0169"], target_text=None, target_fact_ids=[],
                      measurements=[cited("baseline", 11.8), cited("baseline", 12.4), cited("final", 3.9)],
                      derived=[CalcRequest(fn="mean_of", calc_id="C-avg", args_json=json.dumps({"values": [{"value": 11.8, "fact_id": "F-0169"}, {"value": 12.4, "fact_id": "F-0169"}], "decimals": 1})),
                               CalcRequest(fn="difference", calc_id="C-red", args_json=json.dumps({"a": {"value": 3.9, "fact_id": "F-0169"}, "b": "C-avg", "decimals": 1}))],
                      status="n/a", status_fact_ids=[], contributors=[], conflict_ids=[], claim_status="usable", caveat=None, refusal_reason=None,
                      assumption=False, definition_changed=False, definition_change_fact_ids=[])
    table = Calculator(tmp_path, tmp_path / "run", facts={"F-0169": fact169})
    (out,), _ = metrics.build_cards(MetricsOutput(cards=[card], refused=[]), table, {"F-0169": fact169}, {})
    assert [d["calc_id"] for d in out["derived"]] == ["C-avg", "C-red"] and out["derived"][1]["display"] == "-8.2"
    card_no_base = card.model_copy(update={"measurements": [cited("other", 11.8), cited("other", 12.4), cited("final", 3.9)]})
    (out2,), _ = metrics.build_cards(MetricsOutput(cards=[card_no_base], refused=[]), table, {"F-0169": fact169}, {})
    assert [d["calc_id"] for d in out2["derived"]] == ["C-avg"] and [w["calc_id"] for w in out2["working_notes"]] == ["C-red"]
