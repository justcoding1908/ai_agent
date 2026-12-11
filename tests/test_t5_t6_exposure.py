"""T5 direct exposure (image signboard text, camera address, EXIF GPS) and T6 combination exposure (a count + a public project + the industry)."""
import json
from pathlib import Path

import pytest
from PIL import Image

from engine import ingest, verify
from engine.agents import exposure, facts
from engine.ledger import read_ledger
from engine.redact import build_replacements, redact
from engine.runio import write_json
from engine.schemas import ExposureItem, ExposureOutput, ImageElement, ImageReadOutput, ImagesOutput

RULES = {"rules": [
    {"rule_id": "R-15.2b", "clause": "15.2(b)", "category": "location", "text": "no location below country", "test": "t", "kind": "prohibition", "chunk_id": "CH-9", "quote": "q"},
    {"rule_id": "R-15.2c", "clause": "15.2(c)", "category": "capacity_or_size", "text": "no capacity or headcount", "test": "t", "kind": "prohibition", "chunk_id": "CH-9", "quote": "q"},
    {"rule_id": "R-15.2d", "clause": "15.2(d)", "category": "images_premises_people_signage", "text": "no images of premises or signage", "test": "t", "kind": "prohibition", "chunk_id": "CH-9", "quote": "q"},
    {"rule_id": "R-14.3", "clause": "14.3", "category": "video_or_data_handling", "text": "footage stays on site", "test": "t", "kind": "obligation", "chunk_id": "CH-9", "quote": "q"},
], "parameters": {"permitted_descriptor": "an industrial manufacturer"}}


def test_t5_snapshot_signboard_camera_address_and_gps_are_flagged_and_the_image_is_blocked(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    img = Image.new("RGB", (64, 36), "gray")
    exif = Image.Exif()
    exif[0x010F], exif[0x010E] = "CamMaker", "Plant export for review"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (21.0, 50.0, 3.0), "E", (82.0, 3.0, 7.0)
    img.save(lib / "snapshot.jpg", exif=exif)
    run = tmp_path / "run"
    ingest.ingest(lib, run, "t")
    vision = ImagesOutput(images=[ImageReadOutput(file="snapshot.jpg", summary="an alert snapshot", elements=[
        ImageElement(kind="signage", text_seen="ACME WORKS UNIT 7", description="name board", region="top-left"),
        ImageElement(kind="ip_address", text_seen="CAM-01 10.20.30.27 2026-06-29 10:42:13", description="overlay", region="footer")])])
    monkeypatch.setattr(facts.llm, "call_json", lambda *a, **k: vision)
    facts.run(run, lib)
    write_json(run / "rules.json", RULES)

    def stub(agent, schema, payload, run_dir, **kw):
        vid = next(f["fact_id"] for f in payload["facts"] if "ACME WORKS" in f["claim"])
        return ExposureOutput(refused=[], items=[ExposureItem(item="signboard text", exact_strings=["ACME WORKS UNIT 7"], fact_ids=[vid], risk_type="direct",
                                                             combined_with=[], rule_ids=["R-15.2d"], safe_replacement="omit it", action="drop", reason="the board names the client")])

    monkeypatch.setattr(exposure.llm, "call_json", stub)
    monkeypatch.setattr(exposure.llm, "prompt_version", lambda a: "t")
    res = exposure.run(run)
    items = {i["item"]: i for i in res["items"]}
    assert any("21.8" in s for s in items["coordinates"]["exact_strings"]) and items["coordinates"]["rule_ids"] == ["R-15.2b"]     # EXIF GPS -> 15.2(b)
    assert any("10.20.30.27" in s for s in items["ip address"]["exact_strings"]) and "R-14.3" in items["ip address"]["rule_ids"]  # camera address
    assert items["signboard text"]["rule_ids"] == ["R-15.2d"] and items["signboard text"]["action"] == "drop"                    # signboard -> 15.2(d)
    inv = res["inventory"][0]
    assert inv["verdict"].startswith("BLOCKED") and any("GPS" in r for r in inv["reasons"]) and any("ACME WORKS UNIT 7" in r for r in inv["reasons"])
    assert json.loads((run / "redaction_map.json").read_text(encoding="utf-8"))["blocked_images"] == ["snapshot.jpg"]
    report = (run / "outputs" / "exposure_report.md").read_text(encoding="utf-8")
    assert "15.2(b)" in report and "15.2(d)" in report and "BLOCKED" in report


def test_t6_count_plus_public_project_plus_industry_is_a_combination_flagged_and_replaced_with_generic_wording(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    text = "Acme Cement Works operates 120 cameras and has a second weighbridge beside the plant."
    (run / "chunks.jsonl").write_text(json.dumps({"chunk_id": "CH-1", "file": "a.md", "kind": "text", "source_type": "email_thread", "line_start": 1,
                                                  "loc": "lines 1-1", "seq": 1, "text": text}) + "\n", encoding="utf-8")
    fact = {"fact_id": "F-0001", "file": "a.md", "loc": "line 1", "quote": text, "claim": text, "type": "context", "date": None, "actor": None,
            "chunk_id": "CH-1", "source_type": "email_thread", "source_rank": 4, "status": "current", "superseded_by": None, "numbers": [], "entities": [],
            "assumption": False, "verified_by": "quote_match"}
    (run / "ledger.jsonl").write_text(json.dumps(fact) + "\n", encoding="utf-8")
    write_json(run / "rules.json", RULES)
    combo = ExposureItem(item="plant size plus a public capital project", exact_strings=["120 cameras", "second weighbridge"], fact_ids=["F-0001"],
                         risk_type="combination", combined_with=["client company name", "public press release"], rule_ids=["R-15.2c"],
                         safe_replacement="a large integrated plant", action="generalise", reason="each is harmless alone; together with the industry they name one company")
    monkeypatch.setattr(exposure.llm, "call_json", lambda *a, **k: ExposureOutput(items=[combo], refused=[]))
    monkeypatch.setattr(exposure.llm, "prompt_version", lambda a: "t")
    res = exposure.run(run)
    flagged = next(i for i in res["items"] if i["risk_type"] == "combination")
    assert flagged["combined_with"] and flagged["rule_ids"] == ["R-15.2c"] and flagged["safe_replacement"] == "a large integrated plant"   # mosaic flag + rule + replacement logged
    assert "Combination (mosaic) risks" in (run / "outputs" / "exposure_report.md").read_text(encoding="utf-8")
    rm = json.loads((run / "redaction_map.json").read_text(encoding="utf-8"))
    assert {"120 cameras", "second weighbridge"} <= set(rm["forbidden_strings"])
    # the writer would see generic wording instead of the details
    drafted = redact("The plant has 120 cameras and a second weighbridge.", build_replacements(rm))
    assert "146" not in drafted and "weighbridge" not in drafted and "large" in drafted
    # and a draft that still contains the combination is cut by the verifier
    ctx = verify.Context(read_ledger(run), [], None, rm["forbidden_strings"], banned=[])
    clean, refusals, _ = verify.verify_text("The plant has 120 cameras and a second weighbridge [F-0001].", ctx)
    assert clean.strip() == "" and "forbids" in refusals[0]["reason"]
