"""Orchestrator: a plain Python state machine that runs the agent chain in a fixed order and halts at the human gates.

ingest -> RULEBOOK (always first) -> facts -> reconcile -> timeline -> metrics -> exposure -> [H1]
       -> writer -> media -> approval packager -> claim verifier -> [H2] -> export (explicit, only with both approvals)

A stage whose output already exists is skipped (use force=True to redo it). Nothing is exported automatically.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
from datetime import datetime
from pathlib import Path

import yaml

from engine import gates, ingest, verify
from engine.agents import exposure, facts, metrics, reconcile, rulebook, timeline
from engine.runio import log_stage

ROOT = Path(__file__).resolve().parent.parent


class OrderError(RuntimeError):
    pass


def logged_stages(run_dir: Path) -> list[str]:
    path = run_dir / "run_log.jsonl"
    return [json.loads(l)["stage"] for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []


def check_rulebook_first(run_dir: Path) -> None:
    """The contract is read first: no agent other than ingest/rulebook may run before rules.json exists."""
    if not (run_dir / "rules.json").exists() or "rulebook" not in logged_stages(run_dir):
        raise OrderError("the rulebook agent has not run: the contract must be read before any other agent")
    order = [s for s in logged_stages(run_dir) if s not in ("ingest", "rulebook")]
    if order and logged_stages(run_dir).index("rulebook") > logged_stages(run_dir).index(order[0]):
        raise OrderError("run log shows an agent ran before the rulebook")


def _analysis_stages(library: Path, workers: int):
    # (name, function(run_dir), outputs that mean 'done')
    return [
        ("rulebook", lambda d: rulebook.run(d), ["rules.json"]),
        ("facts", lambda d: facts.run(d, library, workers), ["ledger.jsonl"]),
        ("reconcile", lambda d: reconcile.run(d, library), ["conflicts.json"]),
        ("timeline", lambda d: timeline.run(d), ["outputs/story_spine.md"]),
        ("metrics", lambda d: metrics.run(d, library), ["outputs/results_sheet.md"]),
        ("exposure", lambda d: exposure.run(d), ["outputs/exposure_report.md"]),
    ]


def _post_h1_stages():
    # modules are imported lazily so the pipeline can say plainly when a stage is not built yet
    return [("writer", "engine.agents.writer", ["drafts/case_study.md"]),
            ("media", "engine.agents.media", ["outputs/media"]),
            ("approval", "engine.agents.approval", ["drafts/approval_sheet.md"])]


def run_pipeline(run_id: str, library: Path, runs_dir: Path = Path("runs"), *, workers: int = 2, force: bool = False,
                 do_export: bool = False, outbox: Path = Path("outbox"), media_config: Path | None = None) -> dict:
    """Run until the next gate or the end. Returns {status, stage, message}."""
    run_dir = runs_dir / run_id
    result = lambda status, stage, msg="": {"run_id": run_id, "status": status, "stage": stage, "message": msg}  # noqa: E731
    if not (run_dir / "chunks.jsonl").exists() or force:
        ingest.ingest(library, run_dir, run_id)
    for name, fn, outs in _analysis_stages(library, workers):
        if name != "rulebook":
            check_rulebook_first(run_dir)
        if force or not all((run_dir / o).exists() for o in outs):
            fn(run_dir)
    # ---- H1
    if not gates.is_approved(run_dir, "H1"):
        return result("awaiting_H1", "h1", "delivery lead must approve story spine, results sheet and exposure report")
    cfg = yaml.safe_load((ROOT / "config" / "project.yaml").read_text(encoding="utf-8"))
    profiles = {n: "addressed" for n in cfg["verifier"]["addressed_files"]}
    for name, module, outs in _post_h1_stages():
        gates.require_h1(run_dir, name)   # belt and braces: each stage also checks for itself
        if force or not all((run_dir / o).exists() for o in outs):
            try:
                mod = importlib.import_module(module)
            except ModuleNotFoundError:
                return result("stopped", name, f"stage '{name}' is not built yet")
            mod.run(run_dir, **({"cfg_path": media_config or ROOT / cfg["media_config"]} if name == "media" else {}))
        if name == "writer" and (force or not (run_dir / "outputs" / "case_study.md").exists()):
            verify.run(run_dir, profiles)   # the case study is verified BEFORE the approval packager embeds it verbatim
    verify.run(run_dir, profiles)
    # ---- H2
    if not gates.is_approved(run_dir, "H2"):
        return result("awaiting_H2", "h2", "account owner must approve the pack; the outbox stays empty until then")
    if do_export:
        dest = gates.export(run_dir, outbox)
        log_stage(run_dir, "export", dest=str(dest), ts_local=datetime.now().isoformat(timespec="seconds"))
        return result("exported", "export", str(dest))
    return result("approved", "export", "both gates approved; export has not been requested")


SETTINGS = "run_settings.json"


def resolve_settings(run_dir: Path, library: Path | None, media_config: Path | None) -> tuple[Path, Path | None]:
    """A new run records its library folder and media wording file; resuming the run reuses them, so a run started on one
    folder never silently continues on another. Defaults: config/project.yaml."""
    saved = json.loads((run_dir / SETTINGS).read_text(encoding="utf-8")) if (run_dir / SETTINGS).exists() else {}
    cfg = yaml.safe_load((ROOT / "config" / "project.yaml").read_text(encoding="utf-8"))
    lib = library or (Path(saved["library"]) if saved.get("library") else Path(cfg.get("library_path", "library")))
    media = media_config or (Path(saved["media_config"]) if saved.get("media_config") else None)
    if saved and library and Path(saved["library"]).resolve() != library.resolve():
        raise ValueError(f"run {run_dir.name} was started on {saved['library']}; start a new run id for another folder")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / SETTINGS).write_text(json.dumps({"library": str(lib), "media_config": str(media) if media else None}, indent=2), encoding="utf-8")
    return lib, media


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the case-study engine until the next human gate")
    ap.add_argument("--run-id", default=datetime.now().strftime("run_%Y%m%d_%H%M%S"))
    ap.add_argument("--library", default=None, type=Path, help="project folder (default: the run's saved folder, else config)")
    ap.add_argument("--media-config", default=None, type=Path, help="media wording file (default: the run's saved file, else config)")
    ap.add_argument("--runs-dir", default="runs", type=Path)
    ap.add_argument("--workers", default=2, type=int)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--export", action="store_true", help="export to outbox/ if both gates are approved")
    args = ap.parse_args(argv)
    library, media = resolve_settings(args.runs_dir / args.run_id, args.library, args.media_config)
    res = run_pipeline(args.run_id, library, args.runs_dir, workers=args.workers, force=args.force, do_export=args.export, media_config=media)
    print(json.dumps(res, indent=2))
    return 0 if res["status"] in ("awaiting_H1", "awaiting_H2", "approved", "exported") else 1


if __name__ == "__main__":
    sys.exit(main())
