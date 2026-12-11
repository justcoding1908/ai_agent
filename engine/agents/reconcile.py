"""A3 Reconciler: ledger -> conflicts.json, and updates fact status (current / superseded / disputed) in ledger.jsonl.

The LLM groups facts that disagree and picks a winner by the source ranking. Code checks that every cited fact_id exists,
applies the statuses, flags any pick that breaks the ranking for human review, and always keeps the losing source + reason.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from engine import llm, methods
from engine.ledger import load_ranks, read_ledger, write_ledger
from engine.runio import log_stage, write_json
from engine.schemas import ReconcileOutput

RANKING_TEXT = ("1 signed requirements/contract/change request > 2 recomputed raw data > 3 signed certificate, tracker, "
                "repository records > 4 meeting or email statement > 5 vendor sales/proposal material")
SKIP_VERIFIED_BY = {"exif", "vision", "table_header"}


def _compact(f: dict) -> dict:
    return {"fact_id": f["fact_id"], "file": f["file"], "source_type": f["source_type"], "source_rank": f["source_rank"],
            "date": f["date"], "type": f["type"], "actor": f["actor"], "claim": f["claim"],
            "numbers": [f"{n['v']:g} {n['unit']} ({n['label']})" for n in f["numbers"]], "entities": f["entities"],
            "assumption": f["assumption"]}


def run(run_dir: Path, library: Path | None = None) -> dict:
    ledger = read_ledger(run_dir)
    by_id = {f["fact_id"]: f for f in ledger}
    ranks = load_ranks()
    series = []
    if library is not None and (run_dir / "manifest.json").exists():   # deterministic: tables whose source/method/cohort column changes value
        series = methods.detect_series_changes(library, json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["files"])
    payload = {"ranking": RANKING_TEXT,
               "facts": [_compact(f) for f in ledger if f.get("verified_by") not in SKIP_VERIFIED_BY],
               "series_changes": [{k: s[k] for k in ("file", "column", "kind", "values", "switch_date", "ranges")} for s in series]}
    out = llm.call_json("reconciler", ReconcileOutput, payload, run_dir)

    conflicts, dropped = [], []
    for c in out.conflicts:
        cited = set(c.fact_ids) | set(c.losers) | ({c.winner} if c.winner else set())
        missing = sorted(cited - by_id.keys())
        if missing or not c.losers:
            dropped.append({"topic": c.topic, "reason": f"unknown fact ids {missing}" if missing else "no losers listed"})
            continue
        item = c.model_dump()
        item["conflict_id"] = f"X-{len(conflicts) + 1:03d}"
        item["winner_detail"] = {k: by_id[c.winner][k] for k in ("file", "loc", "quote", "source_rank")} if c.winner else None
        item["losers_detail"] = [{"fact_id": i, **{k: by_id[i][k] for k in ("file", "loc", "quote", "source_rank")}} for i in c.losers]
        # a "conflict" (same quantity, same method) must be won by the better-ranked source; otherwise a person must look
        wr = by_id[c.winner]["source_rank"] if c.winner else None
        item["needs_human_review"] = bool(c.kind == "conflict" and wr is not None and wr > min(by_id[i]["source_rank"] for i in c.losers))
        conflicts.append(item)

    for c in conflicts:
        for lid in c["losers"]:
            f = by_id[lid]
            if c["kind"] == "superseded":
                f["status"], f["superseded_by"] = "superseded", c["winner"]
            elif c["kind"] in ("different_method", "conflict"):
                if f["status"] == "current":
                    f["status"], f["superseded_by"] = "disputed", c["winner"]
            if c["claim_to_refuse"]:
                f["refuse_claim"] = True
    write_ledger(run_dir, ledger)

    result = {"run_id": run_dir.name, "ranking": RANKING_TEXT, "conflicts": conflicts, "refused": out.refused,
              "dropped_by_verifier": dropped, "series_changes": series}
    write_json(run_dir / "conflicts.json", result)
    log_stage(run_dir, "reconcile", n_conflicts=len(conflicts), n_dropped=len(dropped),
              prompt_version=llm.prompt_version("reconciler"))
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A3 Reconciler: ledger -> conflicts.json")
    ap.add_argument("--run-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    res = run(args.run_dir)
    print(f"{len(res['conflicts'])} conflicts, {len(res['dropped_by_verifier'])} dropped")
    for c in res["conflicts"]:
        flag = " [NEEDS REVIEW]" if c["needs_human_review"] else ""
        print(f"  {c['conflict_id']} {c['kind']:<16} {c['topic']} -> winner {c['winner']} losers {c['losers']}"
              f"{' REFUSE' if c['claim_to_refuse'] else ''}{flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
