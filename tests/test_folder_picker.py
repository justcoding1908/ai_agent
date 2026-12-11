"""Starting a run on any project folder from the app: safe zip unpacking, folder checks, a run remembers its folder, and the
neutral media wording draws a chart for results that are not named K1-K4. Offline."""
import io
import json
import zipfile
from pathlib import Path

import pytest
import yaml

from engine import orchestrator
from engine.agents import media
from ui import helpers as H

ROOT = Path(__file__).resolve().parent.parent


def zipped(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_an_uploaded_zip_is_unpacked_and_its_single_top_folder_is_the_library(tmp_path):
    lib = H.extract_project_zip(zipped({"proj/contract.md": "c", "proj/data/kpi.csv": "a,b\n1,2\n", "__MACOSX/x": "junk", "proj/.DS_Store": "j"}), tmp_path / "u")
    assert lib.name == "proj" and (lib / "data" / "kpi.csv").exists()
    assert not (tmp_path / "u" / "__MACOSX").exists() and not (lib / ".DS_Store").exists()


def test_a_zip_that_tries_to_write_outside_its_folder_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unsafe path"):
        H.extract_project_zip(zipped({"../escape.md": "x"}), tmp_path / "u")
    assert not (tmp_path / "escape.md").exists()


def test_folder_checks_and_run_ids():
    assert H.check_project_folder(ROOT / "tests" / "fixtures" / "mini_library") is None
    assert "not found" in H.check_project_folder(ROOT / "no_such_folder")
    assert H.valid_run_id("run_new-1") and not H.valid_run_id("../x") and not H.valid_run_id("")


def test_a_run_remembers_its_folder_and_refuses_to_continue_on_another(tmp_path):
    run = tmp_path / "r1"
    lib, med = orchestrator.resolve_settings(run, tmp_path / "projA", tmp_path / "m.yaml")
    assert lib == tmp_path / "projA" and med == tmp_path / "m.yaml"
    assert orchestrator.resolve_settings(run, None, None) == (tmp_path / "projA", tmp_path / "m.yaml")   # resume: same folder
    with pytest.raises(ValueError, match="start a new run id"):
        orchestrator.resolve_settings(run, tmp_path / "projB", None)


def test_the_neutral_media_wording_charts_results_with_any_names(tmp_path):
    cfg = yaml.safe_load((ROOT / "config" / "industry_media_generic.yaml").read_text(encoding="utf-8"))
    m = lambda role, label, v: {"role": role, "label": label, "calc_id": f"C-{label}", "headline": None, "cited": None, "signed_mismatch": False,  # noqa: E731
                                "entry": {"result": v, "display": f"{v} days"}, "filter": {}}
    card = {"kpi_id": "LEAD-TIME", "title": "Lead time", "claim_status": "usable", "status": "n/a", "status_fact_ids": [],
            "target_fact_ids": [], "measurements": [m("baseline", "start", 9.0), m("final", "end", 4.0)]}
    res = media.build_results_chart({"assets": cfg["assets"], "cards": [card], "by_id": {}}, tmp_path)
    assert res and res["numbers"][:2] == ["9.0 days", "4.0 days"]
