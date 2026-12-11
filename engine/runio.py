"""Small helpers for reading and writing the files of a run (runs/<run_id>/)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


CITE_LEGEND = ("**How to read the references:** `[F-0123]` is a fact in this run's `ledger.jsonl`: the source file, line and the "
               "exact quote it came from (the file and quote are also shown next to it, so you can check them in the library directly). "
               "`C-…` is a calculation in `calc_log.json`: the function, data file, filter, rows used and result, so the number can be "
               "recomputed by hand. In the app, the 'Trace a claim' tab looks up any of these ids.")


def load_chunks(run_dir: Path) -> list[dict]:
    path = run_dir / "chunks.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def log_stage(run_dir: Path, stage: str, **fields) -> None:
    """Append one line to run_log.jsonl (the order of lines proves the order of stages)."""
    rec = {"run_id": run_dir.name, "stage": stage, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **fields}
    with (run_dir / "run_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def add_refusals(run_dir: Path, stage: str, items: list[dict]) -> None:
    """Append refused/removed items to refusal_log.json (nothing is dropped silently)."""
    path = run_dir / "refusal_log.json"
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    log = [e for e in log if e.get("stage") != stage] + [{"stage": stage, **i} for i in items]
    write_json(path, log)


def visible_runs(names: list[str], ui_cfg: dict) -> tuple[list[str], int]:
    """-> (run names to offer, index of the default). Runs that match a hide rule are not offered; the configured default comes first."""
    hide_p, hide_c = tuple(ui_cfg.get("hide_prefixes", [])), ui_cfg.get("hide_contains", [])
    shown = sorted((n for n in names if not n.startswith(hide_p) and not any(c in n for c in hide_c)), reverse=True)
    default = ui_cfg.get("default_run")
    return shown, (shown.index(default) if default in shown else 0)
