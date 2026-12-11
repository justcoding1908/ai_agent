"""A2 Fact extractor: chunks -> ledger.jsonl.

Text documents are sent to the LLM in batches (several whole documents per call: the free tier allows few requests per
day). Code then keeps only facts whose quote really occurs in the chunk, strips numbers that are not in the quote, and
pins each fact to a file line. Raw numeric exports are not read by the LLM (their numbers come only through calc.py):
they get one deterministic 'dataset' fact each. Images get EXIF facts (code) and visible-content facts (vision LLM).
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from engine import llm
from engine.ledger import file_line_of, load_ranks, source_rank, verify_numbers, write_ledger
from engine.runio import load_chunks, log_stage, write_json
from engine.schemas import FactsOutput, ImagesOutput

BATCH_CHARS = 24000  # about 6k tokens of input per call


def _record(chunk, ranks, **f) -> dict:
    return {"file": chunk["file"], "chunk_id": chunk["chunk_id"], "source_type": chunk["source_type"],
            "source_rank": source_rank(chunk["source_type"], ranks), "status": "current", "superseded_by": None,
            "date": None, "actor": None, "entities": [], "numbers": [], "assumption": False, **f}


def make_batches(chunks: list[dict], budget: int = BATCH_CHARS) -> list[list[dict]]:
    """Group consecutive whole files into batches of at most `budget` characters (a bigger file gets its own batch)."""
    by_file: dict[str, list[dict]] = {}
    for c in chunks:
        by_file.setdefault(c["file"], []).append(c)
    batches, cur, size = [], [], 0
    for file_chunks in by_file.values():
        n = sum(len(c["text"]) for c in file_chunks)
        if cur and size + n > budget:
            batches.append(cur)
            cur, size = [], 0
        cur.extend(file_chunks)
        size += n
    if cur:
        batches.append(cur)
    return batches


def _extract_batch(batch: list[dict], run_dir: Path, ranks: dict) -> tuple[list[dict], list[dict]]:
    docs: dict[str, dict] = {}
    for c in batch:
        d = docs.setdefault(c["file"], {"file": c["file"], "source_type": c["source_type"], "chunks": []})
        d["chunks"].append({"chunk_id": c["chunk_id"], "loc": c["loc"], "text": c["text"]})
    out = llm.call_json("fact_extractor", FactsOutput, {"documents": list(docs.values())}, run_dir)

    by_id = {c["chunk_id"]: c for c in batch}
    facts, rejected = [], []
    for c in out.facts:
        chunk = by_id.get(c.chunk_id)
        line = file_line_of(chunk, c.quote) if chunk else None
        if line is None:  # wrong chunk_id? look for the quote in the other chunks of the batch
            for other in batch:
                line = file_line_of(other, c.quote)
                if line is not None:
                    chunk = other
                    break
        if line is None:
            rejected.append({"chunk_id": c.chunk_id, "claim": c.claim, "reason": "quote not found in chunk"})
            continue
        kept, dropped = verify_numbers(c.quote, [n.model_dump() for n in c.numbers])
        for n in dropped:
            rejected.append({"chunk_id": chunk["chunk_id"], "claim": c.claim, "reason": f"number {n['v']} not in quote (removed)"})
        facts.append(_record(chunk, ranks, loc=f"line {line}", quote=c.quote, claim=c.claim, type=c.type, date=c.date,
                             actor=c.actor, entities=c.entities, numbers=kept, assumption=c.assumption,
                             verified_by="quote_match"))
    return facts, rejected


def _dataset_fact(chunk: dict, ranks: dict, manifest_entry: dict) -> dict:
    header = chunk["text"].split("\n", 1)[0]
    return _record(chunk, ranks, loc="line 1", quote=header, type="definition", verified_by="table_header",
                   claim=(f"Raw data table with {manifest_entry.get('n_rows')} rows and columns: {header}. "
                          "Figures from it are computed only by calc.py (see calc_log.json)."),
                   entities=["dataset"])


def _image_facts(img_chunks: list[dict], run_dir: Path, library: Path, ranks: dict) -> dict[str, list[dict]]:
    """EXIF/embedded metadata (code) + visible content (one vision call for all images) -> facts per chunk_id."""
    per_chunk: dict[str, list[dict]] = {}
    for chunk in img_chunks:
        meta, facts = chunk["meta"], []
        if meta.get("has_gps") and meta.get("exif_gps_decimal"):
            g = meta["exif_gps_decimal"]
            facts.append(_record(chunk, ranks, loc="EXIF GPS", quote=f"GPS {g['lat']}, {g['lon']}", type="context",
                                 claim=f"The image file carries embedded GPS coordinates ({g['lat']}, {g['lon']}).",
                                 entities=["exif", "gps"], verified_by="exif"))
        for k, v in meta.get("exif", {}).items():
            if k != "GPSInfo":
                facts.append(_record(chunk, ranks, loc=f"EXIF {k}", quote=f"{k}: {v}", type="context",
                                     claim=f"The image file's EXIF field {k} is '{v}'.", entities=["exif"], verified_by="exif"))
        for k, v in meta.get("embedded_info", {}).items():
            facts.append(_record(chunk, ranks, loc=f"embedded {k}", quote=f"{k}: {v}", type="context",
                                 claim=f"The image file carries embedded metadata {k} = '{v}'.",
                                 entities=["image_metadata"], verified_by="exif"))
        per_chunk[chunk["chunk_id"]] = facts

    payload = {"images": [{"file": c["file"], "metadata_summary": {"format": c["meta"]["format"],
                                                                     "size": f"{c['meta']['width']}x{c['meta']['height']}",
                                                                     "has_exif": c["meta"]["has_exif"]}} for c in img_chunks]}
    out = llm.call_json("image_reader", ImagesOutput, payload, run_dir, images=[library / c["file"] for c in img_chunks])
    by_file = {c["file"]: c for c in img_chunks}
    for img in out.images:
        chunk = by_file.get(img.file)
        if chunk is None:
            continue
        fs = per_chunk[chunk["chunk_id"]]
        fs.append(_record(chunk, ranks, loc="image", quote=img.summary, type="context", claim=f"Image content: {img.summary}",
                          entities=["image"], verified_by="vision"))
        for el in img.elements:
            fs.append(_record(chunk, ranks, loc=f"image: {el.region}", quote=el.text_seen or el.description, type="context",
                              claim=f"Visible in the image ({el.kind}): {el.description}"
                                    + (f" Text reads: '{el.text_seen}'." if el.text_seen else ""),
                              entities=["image", el.kind], verified_by="vision"))
    return per_chunk


def run(run_dir: Path, library: Path, workers: int = 2) -> dict:
    ranks = load_ranks()
    manifest = {e["file"]: e for e in json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["files"]}
    chunks = load_chunks(run_dir)
    by_chunk: dict[str, list[dict]] = {c["chunk_id"]: [] for c in chunks}
    rejected: list[dict] = []
    errors: list[dict] = []

    text_chunks = []
    for c in chunks:
        if c["kind"] == "image":
            continue
        if c["source_type"] in ranks["skip_llm_types"]:
            if c["seq"] == 1:
                by_chunk[c["chunk_id"]] = [_dataset_fact(c, ranks, manifest[c["file"]])]
        else:
            text_chunks.append(c)

    def work(batch):
        try:
            return _extract_batch(batch, run_dir, ranks), None
        except llm.LLMError as e:
            return ([], []), {"files": sorted({c["file"] for c in batch}), "error": str(e)}

    batches = make_batches(text_chunks)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for (facts, rej), err in ex.map(work, batches):
            for f in facts:
                by_chunk[f["chunk_id"]].append(f)
            rejected.extend(rej)
            if err:
                errors.append(err)

    img_chunks = [c for c in chunks if c["kind"] == "image"]
    if img_chunks:
        try:
            for cid, fs in _image_facts(img_chunks, run_dir, library, ranks).items():
                by_chunk[cid] = fs
        except llm.LLMError as e:
            errors.append({"files": [c["file"] for c in img_chunks], "error": str(e)})

    all_facts = []
    for chunk in chunks:  # deterministic order => stable fact ids
        for f in by_chunk[chunk["chunk_id"]]:
            all_facts.append({"fact_id": f"F-{len(all_facts) + 1:04d}", **f})
    write_ledger(run_dir, all_facts)
    write_json(run_dir / "ledger_rejected.json", {"rejected_by_verifier": rejected, "errors": errors})
    log_stage(run_dir, "facts", n_facts=len(all_facts), n_rejected=len(rejected), n_errors=len(errors),
              n_batches=len(batches), prompt_version=llm.prompt_version("fact_extractor"))
    return {"n_facts": len(all_facts), "n_batches": len(batches), "rejected": rejected, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A2 Fact extractor: chunks -> ledger.jsonl")
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--library", default="library", type=Path)
    ap.add_argument("--workers", default=2, type=int)
    args = ap.parse_args(argv)
    res = run(args.run_dir, args.library, args.workers)
    print(f"{res['n_facts']} facts in {res['n_batches']} text batches; {len(res['rejected'])} rejected by verifier; "
          f"{len(res['errors'])} errors")
    for e in res["errors"]:
        print("  ERROR", e)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
