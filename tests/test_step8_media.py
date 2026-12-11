"""A8 media maker: industry choice, assets drawn only from cited facts and verified numbers, the re-scan, and the calculator formula."""
import json
import shutil
import subprocess

import pytest
from PIL import Image

from tests.h1 import approve_h1
from engine import gates
from engine.agents import media
from engine.runio import write_json

CFG = media.load_cfg()


def fact(i, claim, numbers=(), source_type="email_thread"):
    return {"fact_id": i, "file": "f.md", "loc": "line 1", "quote": claim, "claim": claim, "type": "result", "date": None, "actor": None,
            "chunk_id": "CH-1", "source_type": source_type, "source_rank": 4, "status": "current", "superseded_by": None,
            "numbers": [{"v": v, "unit": "", "label": ""} for v in numbers], "entities": [], "assumption": False, "verified_by": "quote_match"}


LEDGER = [
    fact("F-1", "The plant uses its existing cameras without replacing them"),
    fact("F-2", "Edge servers sit on-premise in the server room"),
    fact("F-3", "Photos open on the console inside the plant network"),
    fact("F-4", "Alert messages are text only"),
    fact("F-5", "Vendor access is through the jump host only"),
    fact("F-6", "No internet egress is allowed"),
    fact("F-7", "The face module was removed"),
    fact("F-8", "The system detects a missing helmet or vest"),
    fact("F-9", "Gang leaders now see proof not punishment on the photo"),
    fact("F-10", "The false alarm rate is sampled by the client team"),
    fact("F-11", "Target is at least 90% PPE compliance", [90]),
    fact("F-12", "Detention paid was 11.8 lakh in June and an estimated 3.9 lakh in September", [11.8, 3.9]),
]


def entry(cid, result, display):
    return {"calc_id": cid, "display": display, "result": result, "derivation": "d", "fn": "ratio_sum", "file": None, "rows_used": 1, "unit": "%",
            "filter": {}}


def meas(role, label, cid, result, display, **kw):
    return {"role": role, "label": label, "calc_id": cid, "entry": entry(cid, result, display), "cited_fact_id": None, "cited": None, **kw}


CARDS = [
    {"kpi_id": "K1", "title": "KPI K1: PPE Compliance", "claim_status": "usable", "status": "met", "status_fact_ids": ["F-11"], "target_text": "≥ 90% over the last 4 weeks",
     "target_fact_ids": ["F-11"], "assumption": False, "derived": [],
     "measurements": [meas("baseline", "start", "C-b", 68.9, "68.9%"), meas("final", "end", "C-f", 91.1, "91.1%"),
                      meas("other", "Latest 4-week period", "C-l", 94.4, "94.4%"),
                      meas("other", "Context, not a signed baseline: x", "C-x", 1.0, "1.0%"),
                      meas("final", "bad", "C-bad", 4.2, "4.2%", signed_mismatch={"fact_id": "F-11", "numbers": [4.9]})]},
    {"kpi_id": "M1", "title": "Detention spend", "claim_status": "usable_with_caveat", "status": "n/a", "status_fact_ids": [], "target_text": None, "target_fact_ids": [],
     "assumption": True, "derived": [],
     "measurements": [{"role": "baseline", "label": "June", "calc_id": None, "entry": None, "cited_fact_id": "F-12", "cited": {"value": 11.8, "unit": "lakh INR"}},
                      {"role": "final", "label": "Sept", "calc_id": None, "entry": None, "cited_fact_id": "F-12", "cited": {"value": 3.9, "unit": "lakh INR"}}]},
]


@pytest.fixture
def run(tmp_path):
    d = tmp_path / "r"
    d.mkdir()
    (d / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in LEDGER), encoding="utf-8")
    write_json(d / "rules.json", {"rules": [], "parameters": {"permitted_descriptor": "an Indian cement manufacturer"}})
    write_json(d / "redaction_map.json", {"forbidden_strings": ["Acme Works"], "items": []})
    write_json(d / "results_cards.json", CARDS)
    write_json(d / "calc_log.json", [entry("C-b", 68.9, "68.9%"), entry("C-f", 91.1, "91.1%"), entry("C-l", 94.4, "94.4%")])
    approve_h1(d)
    return d


def test_industry_is_chosen_from_the_descriptor_not_one_template():
    assert media.choose_industry("an Indian cement manufacturer industrial AI", CFG)["key"] == "manufacturing_industrial"
    assert media.choose_industry("a hospital group with patient records", CFG)["key"] == "healthcare_regulated"
    assert media.choose_industry("", CFG)["key"] == "generic"


def test_chart_points_skip_context_and_mismatched_values_and_targets_need_a_cited_number():
    labels = CFG["assets"]["stage_labels"]
    pts = media.stage_points(CARDS[0], labels, CFG["assets"]["latest_pattern"])
    assert [p["display"] for p in pts] == ["68.9%", "91.1%", "94.4%"]                 # no context figure, no value that missed the signed one
    by_id = {f["fact_id"]: f for f in LEDGER}
    assert media.target_of(CARDS[0], by_id)[0] == 90.0
    assert media.target_of({**CARDS[0], "target_text": "50% reduction in breaches"}, by_id) is None
    assert media.target_of({**CARDS[0], "target_text": "≥ 95% soon"}, by_id) is None   # 95 is in no cited fact


def test_run_builds_four_labelled_assets_with_cited_numbers_and_clean_images(run):
    res = media.run(run, ocr=False)
    out = run / "outputs" / "media"
    assert sorted(res["kept"]) == ["m1_roi_calculator.html", "m2_day_on_the_line.png", "m3_architecture.png", "m4_results_before_after.png"]
    manifest = {m["file"]: m for m in json.loads((out / "media_manifest.json").read_text(encoding="utf-8"))}
    assert manifest["m2_day_on_the_line.png"]["label"] == "Illustration" and manifest["m3_architecture.png"]["label"] == "Illustration"
    assert manifest["m4_results_before_after.png"]["numbers"][:3] == ["68.9%", "91.1%", "94.4%"]
    assert {"C-b", "C-f"} <= set(manifest["m4_results_before_after.png"]["cites"]) and "F-11" in manifest["m4_results_before_after.png"]["cites"]
    assert "C-media-example-reduction" in manifest["m1_roi_calculator.html"]["cites"]             # example reduction comes from the calculator
    log = {e["calc_id"]: e for e in json.loads((run / "calc_log.json").read_text(encoding="utf-8"))}
    assert log["C-media-example-reduction"]["display"] == "-67%"
    for png in out.glob("*.png"):
        img = Image.open(png)
        assert set(img.info) <= {"dpi"} and not img.getexif()                                      # no software tag, no EXIF


def test_a_statement_without_a_supporting_fact_is_not_drawn(run):
    ledger = [f for f in LEDGER if f["fact_id"] not in ("F-5", "F-7")]                             # no jump host, no face module facts
    (run / "ledger.jsonl").write_text("\n".join(json.dumps(f) for f in ledger), encoding="utf-8")
    media.run(run, ocr=False)
    arch = next(m for m in json.loads((run / "outputs" / "media" / "media_manifest.json").read_text(encoding="utf-8")) if m["file"] == "m3_architecture.png")
    assert not {"F-5", "F-7"} & set(arch["cites"]) and {"F-2", "F-4"} <= set(arch["cites"])


def test_the_rescan_removes_an_asset_that_shows_a_forbidden_string(run):
    write_json(run / "redaction_map.json", {"forbidden_strings": ["removed from the software"], "items": []})   # appears in the architecture drawing
    res = media.run(run, ocr=False)
    assert "m3_architecture.png" in res["refused"] and not (run / "outputs" / "media" / "m3_architecture.png").exists()
    reason = json.loads((run / "refusal_log.json").read_text(encoding="utf-8"))[0]["reason"]
    assert "forbidden identifying string" in reason


def test_too_few_assets_fails_closed(run):
    write_json(run / "results_cards.json", [])                                                       # no chart, no calculator example
    (run / "ledger.jsonl").write_text(json.dumps(LEDGER[1]) + "\n", encoding="utf-8")                # only the edge-server fact
    with pytest.raises(media.MediaError):
        media.run(run, ocr=False)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_calculator_formula_runs_in_a_browser_engine(run, tmp_path):
    media.run(run, ocr=False)
    page = (run / "outputs" / "media" / "m1_roi_calculator.html").read_text(encoding="utf-8")
    assert "http://" not in page and "https://" not in page and "value=\"" not in page.replace('value="50"', "")   # offline, nothing prefilled but the share
    js = page.split("<script>")[1].split("</script>")[0]
    fn = js[js.index("function compute"):js.index("function render")]
    script = ("const vals={cost:100,red:50,share:50,capex:600,opex:0};const num=id=>vals[id];" + fn +
              "const r=compute(50);console.log(JSON.stringify(r));const z=compute(0);console.log(JSON.stringify(z));")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.splitlines()
    r = json.loads(out[0])
    assert r["monthly"] == 25 and r["net"] == 300 and r["payback"] == 24                           # 100 x 50% x 50% = 25 a month; 600 / (300 / 12) = 24
    assert json.loads(out[1])["payback"] is None                                                   # zero share: no payback (NaN serialises to null)


def test_the_media_count_at_h2_ignores_the_manifest(tmp_path):
    d = tmp_path / "r"
    (d / "outputs" / "media").mkdir(parents=True)
    for n in ("a.png", "b.png", "media_manifest.json"):
        (d / "outputs" / "media" / n).write_text("x", encoding="utf-8")
    for rel in gates.gate_config()["h1_files"] + gates.gate_config()["h2_files"]:
        (d / rel).write_text("x", encoding="utf-8")
    gates.record_decision(d, "H1", "approve", "Lead")
    with pytest.raises(gates.ApprovalRequired, match="found 2"):
        gates.record_decision(d, "H2", "approve", "Owner")                                          # two assets + a manifest is still two
