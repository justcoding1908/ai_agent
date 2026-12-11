"""A1 Rulebook: contract chunks -> rules.json. Runs before every other agent; all exposure checks come from rules.json.

The LLM proposes rules; code then verifies each quote really occurs in the cited chunk and drops (and logs) any that
do not, so an invented clause cannot enter the rulebook.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from engine import llm
from engine.runio import load_chunks, log_stage, write_json
from engine.schemas import RulebookOutput

CONTRACT_TYPES = {"contract_clause"}


class NoContractError(RuntimeError):
    pass


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("’", "'").replace("“", '"').replace("”", '"')).strip().lower()


def rule_id_for(clause: str, taken: set[str]) -> str:
    rid = "R-" + re.sub(r"[()\s]", "", clause)
    base, n = rid, 2
    while rid in taken:
        rid, n = f"{base}-{n}", n + 1
    taken.add(rid)
    return rid


def run(run_dir: Path) -> dict:
    chunks = [c for c in load_chunks(run_dir) if c["source_type"] in CONTRACT_TYPES]
    if not chunks:  # fail closed: without a contract we do not know what may be said
        raise NoContractError("no contract/NDA found in the library: the engine cannot decide what may be published")
    by_id = {c["chunk_id"]: c for c in chunks}
    payload = {"chunks": [{k: c[k] for k in ("chunk_id", "file", "loc", "text")} for c in chunks]}

    out = llm.call_json("rulebook", RulebookOutput, payload, run_dir)

    rules, dropped, taken = [], [], set()
    for r in out.rules:
        chunk = by_id.get(r.chunk_id)
        if chunk is None or _norm(r.quote) not in _norm(chunk["text"]):
            dropped.append({"clause": r.clause, "reason": "quote not found in cited chunk", "chunk_id": r.chunk_id})
            continue
        rules.append({"rule_id": rule_id_for(r.clause, taken), **r.model_dump(), "file": chunk["file"], "loc": chunk["loc"]})

    result = {
        "run_id": run_dir.name,
        "source_files": sorted({c["file"] for c in chunks}),
        "rules": rules,
        "parameters": out.parameters.model_dump(),
        "refused": out.refused,
        "dropped_by_verifier": dropped,
    }
    write_json(run_dir / "rules.json", result)
    log_stage(run_dir, "rulebook", n_rules=len(rules), n_dropped=len(dropped), prompt_version=llm.prompt_version("rulebook"))
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A1 Rulebook: contract -> rules.json")
    ap.add_argument("--run-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    res = run(args.run_dir)
    print(f"{len(res['rules'])} rules, {len(res['dropped_by_verifier'])} dropped, from {res['source_files']}")
    for r in res["rules"]:
        print(f"  {r['rule_id']:<10} [{r['category']}] {r['text']}")
    print("parameters:", res["parameters"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
