"""A6 Exposure auditor: all text, data, image text and image metadata -> exposure_report.md (output 3) + redaction_map.json.

Two passes. (1) Deterministic: regex patterns (config/exposure_patterns.yaml) over every chunk and over text/metadata
read from images; each hit is mapped to the contract rules of its category in rules.json. (2) LLM: names, code names,
sizes, public-footprint matches and *combinations* ("mosaic"); every item must cite real ledger facts and real rule ids,
and every exact string must really occur in the library, or it is dropped (and logged).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

from engine import llm, numwords
from engine.ledger import ROOT, norm, read_ledger
from engine.runio import CITE_LEGEND, add_refusals, load_chunks, log_stage, write_json
from engine.schemas import ExposureOutput

PATTERNS_PATH = ROOT / "config" / "exposure_patterns.yaml"
MAX_LOCS = 6


def _loc_of(chunk: dict, pos: int) -> str:
    idx = chunk["text"].count("\n", 0, pos)
    if chunk["kind"] == "table":
        return "line 1" if idx == 0 else f"line {chunk['line_start'] + idx - 1}"
    return f"line {chunk['line_start'] + idx}"


def scan_patterns(chunks: list[dict], ledger: list[dict], cfg: dict) -> dict[str, dict[str, list[dict]]]:
    """-> {pattern type: {matched string: [occurrence, ...]}}"""
    hits: dict[str, dict[str, list[dict]]] = {}

    def add(ptype, s, occ):
        lst = hits.setdefault(ptype, {}).setdefault(s, [])
        if len(lst) < MAX_LOCS and occ not in lst:
            lst.append(occ)

    for p in cfg["patterns"]:
        rx = re.compile(numwords.expand(p["regex"]))      # {NUM} = digits or spelled-out number
        for c in chunks:
            if c["kind"] == "image":
                continue
            for m in rx.finditer(c["text"]):
                add(p["type"], m.group(0).strip(), {"file": c["file"], "loc": _loc_of(c, m.start())})
        for f in ledger:  # text and metadata read from images
            if f.get("verified_by") in ("vision", "exif"):
                for m in rx.finditer(f["claim"] + " " + f["quote"]):
                    add(p["type"], m.group(0).strip(), {"file": f["file"], "loc": f["loc"], "fact_id": f["fact_id"]})
    return hits


def public_phrases(chunks: list[dict], cfg: dict, min_words: int = 5) -> list[str]:
    """Every sentence and clause of a public post, read from the file itself (not only from the facts that were extracted):
    any of them reused in the story links it to the post, its author and the client."""
    out = []
    for c in chunks:
        if c["source_type"] not in cfg.get("public_source_types", []) or c["kind"] == "image":
            continue
        for sent in re.split(r"(?<=[.!?])\s+|\n+", c["text"]):
            sent = sent.strip(" >*_\"'\t")
            if len(sent.split()) < min_words or sent.startswith("#"):
                continue
            out.append(sent)
            out += [p.strip(" .") for p in re.split(r"[,;:—]", sent) if len(p.split()) >= min_words and p.strip(" .") != sent]
    return list(dict.fromkeys(out))


def public_wording_reused(chunks: list[dict], phrases: list[str], cfg: dict) -> list[tuple[str, str, str]]:
    """(file, loc, phrase) where wording from a public post appears in a non-public file (e.g. a draft that quotes it)."""
    out = []
    for c in chunks:
        if c["source_type"] in cfg.get("public_source_types", []) or c["kind"] == "image":
            continue
        low = c["text"].lower()
        for ph in phrases:
            if len(ph.split()) >= 5 and (pos := low.find(ph.lower())) >= 0:
                out.append((c["file"], _loc_of(c, pos), ph))
    return out


def image_inventory(chunks: list[dict], ledger: list[dict], cfg: dict, items: list[dict] | None = None) -> list[dict]:
    bad_kinds = set(cfg["identifying_image_kinds"])
    inv = []
    for c in chunks:
        if c["kind"] != "image":
            continue
        meta, reasons = c["meta"], []
        if meta.get("has_gps"):
            reasons.append(f"EXIF GPS coordinates {meta.get('exif_gps_decimal')}")
        for k, v in meta.get("exif", {}).items():
            if k != "GPSInfo":
                reasons.append(f"EXIF {k}: {v}")
        for f in ledger:
            if f["file"] == c["file"] and f.get("verified_by") == "vision":
                kinds = [e for e in f["entities"] if e in bad_kinds]
                if kinds:
                    reasons.append(f"visible {kinds[0]}: {f['claim'][:110]}")
        # any flagged string (client name, site, address, ...) found in the text read from this image blocks it
        text = norm(" ".join(f["claim"] + " " + f["quote"] for f in ledger if f["file"] == c["file"] and f.get("verified_by") == "vision"))
        seen = set()
        for it in items or []:
            if it["risk_type"] == "direct":
                for st in it["exact_strings"]:
                    if len(st) > 2 and norm(st) in text and (it["item"], st) not in seen:
                        seen.add((it["item"], st))
                        reasons.append(f"text in image contains {it['item']}: {st}")
        inv.append({"file": c["file"], "verdict": "BLOCKED: do not use" if reasons else "no identifying element found by the scan",
                    "reasons": reasons})
    return inv


def run(run_dir: Path) -> dict:
    cfg = yaml.safe_load(PATTERNS_PATH.read_text(encoding="utf-8"))
    rules_doc = json.loads((run_dir / "rules.json").read_text(encoding="utf-8"))  # contract first: no rules, no exposure check
    rules = {r["rule_id"]: r for r in rules_doc["rules"]}
    chunks, ledger = load_chunks(run_dir), read_ledger(run_dir)
    by_id = {f["fact_id"]: f for f in ledger}
    corpus = norm(" ".join(c["text"] for c in chunks if c["kind"] != "image") + " " + " ".join(f["claim"] + " " + f["quote"] for f in ledger))

    # ---- pass 1: deterministic
    hits = scan_patterns(chunks, ledger, cfg)
    items = []
    for p in cfg["patterns"]:
        found = hits.get(p["type"])
        if not found:
            continue
        rids = [r["rule_id"] for r in rules.values() if r["category"] == p["category"]]
        items.append({"item": p["type"].replace("_", " "), "exact_strings": sorted(found), "where": [
                          {**o, "string": s} for s, occs in sorted(found.items()) for o in occs[:2]][:MAX_LOCS + 4],
                      "n_distinct": len(found), "risk_type": "direct", "combined_with": [], "rule_ids": rids,
                      "safe_replacement": p["replacement"], "action": p["action"], "found_by": "pattern scan",
                      "category": p["category"], "redact_input": not p.get("post_llm", False),
                      "reason": f"pattern scan ({p['type']})"})

    # a figure that also appears in a public document (annual report, press release) links the story to the client
    pub_types = set(cfg.get("public_footprint_types", []))
    pub_files = {c["file"] for c in chunks if c["source_type"] in pub_types}
    pub_text = norm(" ".join(c["text"] for c in chunks if c["file"] in pub_files))
    linked = sorted({s for found in hits.values() for s, occ in found.items()
                     if norm(s) in pub_text and any(o["file"] not in pub_files for o in occ)})
    if linked:
        items.append({"item": "figure that matches public information", "exact_strings": linked,
                      "where": [{"file": o["file"], "loc": o["loc"], "string": s} for found in hits.values() for s, occ in found.items()
                                if s in linked for o in occ[:1]][:MAX_LOCS + 4],
                      "n_distinct": len(linked), "risk_type": "direct", "combined_with": [],
                      "rule_ids": [r["rule_id"] for r in rules.values() if r["category"] in ("identity_name_logo", "commercial_terms")][:3],
                      "safe_replacement": "omit the figure; describe the event without its amount",
                      "action": "drop", "found_by": "public-footprint match",
                      "reason": "the same figure is in a public document, so quoting it lets a reader identify the client"})

    # contract and project cost amounts are commercial terms (MSA: confidential): banned, and rewritten as "the project cost"
    money_rx = re.compile(next(p["regex"] for p in cfg["patterns"] if p["type"] == "money_amount"))
    cost_rx = re.compile(cfg.get("commercial_cost_pattern", r"$^"), re.IGNORECASE)
    cost_sources = set(cfg.get("commercial_source_types", []))
    cost_hits: dict[str, list[dict]] = {}
    for f in ledger:
        if f.get("verified_by") == "quote_match" and (f["source_type"] in cost_sources or cost_rx.search(f["claim"])):
            for m in money_rx.finditer(f["claim"] + " " + f["quote"]):
                cost_hits.setdefault(m.group(0).strip(), []).append({"file": f["file"], "loc": f["loc"], "fact_id": f["fact_id"]})
    if cost_hits:
        items.append({"item": "contract or project cost amount", "exact_strings": sorted(cost_hits), "where": [w for v in cost_hits.values() for w in v[:1]][:MAX_LOCS + 4],
                      "n_distinct": len(cost_hits), "risk_type": "direct", "combined_with": [], "category": "commercial_contract", "redact_input": False,
                      "rule_ids": [r["rule_id"] for r in rules.values() if r["category"] == "commercial_terms"][:3],
                      "safe_replacement": "the project cost", "action": "generalise", "found_by": "commercial-cost rule",
                      "reason": "prices, spend and payment amounts are the client's commercial terms (confidential); state the measured benefit, not the cost"})

    # public sources (e.g. a post by client staff): every quote from them is a de-anonymising link
    public = [f for f in ledger if f["source_type"] in cfg.get("public_source_types", []) and f.get("verified_by") == "quote_match"]
    phrases = public_phrases(chunks, cfg)
    if public or phrases:
        rids = [r["rule_id"] for r in rules.values() if r["category"] == "identity_name_logo"]
        strings = sorted({f["quote"] for f in public if len(f["quote"]) > 20} | set(phrases))
        reused = public_wording_reused(chunks, phrases, cfg)
        items.append({"item": "wording from a public post or profile", "exact_strings": strings,
                      "where": ([{"file": f["file"], "loc": f["loc"], "fact_id": f["fact_id"]} for f in public[:MAX_LOCS]]
                                + [{"file": c, "loc": loc, "string": ph} for c, loc, ph in reused])[:MAX_LOCS + 4],
                      "n_distinct": len(strings), "risk_type": "direct", "combined_with": [], "rule_ids": rids,
                      "safe_replacement": "do not quote or paraphrase it; write the point in new words with no link to the post, its author or the client",
                      "action": "drop", "found_by": "public-source rule",
                      "reason": "the file is already public and names the client and the vendor, so reusing its wording or author de-anonymises the story"})

    # combinations found by code: a count or size, a place or distance, and a figure that is also in a public document are each
    # harmless alone; together (with the industry) they can name the client
    groups = {"size or count": [s for t in ("equipment_count", "equipment_count_words", "server_count") for s in hits.get(t, {})],
              "place or distance": [s for t in ("region_name", "distance_to_landmark", "distance_words") for s in hits.get(t, {})],
              "figure in a public document": linked}
    present = {k: v for k, v in groups.items() if v}
    if len(present) >= 2:
        members = [s for v in present.values() for s in v[:3]]
        items.append({"item": "combination of " + ", ".join(present), "exact_strings": members,
                      "where": [{"file": o["file"], "loc": o["loc"], "string": s} for found in hits.values() for s, occ in found.items()
                                if s in members for o in occ[:1]][:MAX_LOCS + 4],
                      "n_distinct": len(members), "risk_type": "combination", "combined_with": list(present), "category": "location",
                      "rule_ids": [r["rule_id"] for r in rules.values() if r["category"] in ("location", "capacity_or_size", "identity_name_logo")][:4],
                      "safe_replacement": f"describe the client only as {rules_doc['parameters'].get('permitted_descriptor') or 'the permitted industry description'}; "
                                          "drop the counts, places, distances and publicly announced projects",
                      "action": "drop", "found_by": "pattern combination",
                      "reason": "each detail is harmless alone, but an industry reader who combines them with the public footprint can name the client"})

    # ---- pass 2: LLM (names, codes, sizes, public footprint, combinations)
    payload = {
        "rules": [{k: r[k] for k in ("rule_id", "clause", "text", "test", "category")} for r in rules.values()],
        "parameters": rules_doc["parameters"],
        "facts": [{"fact_id": f["fact_id"], "file": f["file"], "loc": f["loc"], "claim": f["claim"], "source_type": f["source_type"]}
                  for f in ledger if f.get("verified_by") != "table_header"],
        "already_found": {t: len(v) for t, v in hits.items() if t not in {p["type"] for p in cfg["patterns"] if p.get("post_llm")}},
        "public_footprint_fact_ids": [f["fact_id"] for f in ledger if f["source_type"] == "public_footprint"],
    }
    out = llm.call_json("exposure", ExposureOutput, payload, run_dir)

    dropped = []
    for it in out.items:
        fids = [i for i in it.fact_ids if i in by_id]
        rids = [r for r in it.rule_ids if r in rules]
        strings = [s for s in it.exact_strings if s.strip() and norm(s) in corpus]
        for s in set(it.exact_strings) - set(strings):
            dropped.append({"item": it.item, "reason": f"string not found anywhere in the library: {s[:60]!r}"})
        if not fids:
            dropped.append({"item": it.item, "reason": "no valid fact_id cited"})
            continue
        if it.risk_type == "direct" and not strings:
            dropped.append({"item": it.item, "reason": "direct identifier with no string that occurs in the library"})
            continue
        if set(it.rule_ids) - set(rids):
            dropped.append({"item": it.item, "reason": f"unknown rule ids removed: {sorted(set(it.rule_ids) - set(rids))}"})
        if re.search(r"personnel|staff|people|person|employee", it.item, re.IGNORECASE):  # a full name also leaks as a first or last name
            for st in list(strings):
                parts = st.split()
                if 2 <= len(parts) <= 3 and all(re.fullmatch(r"[A-Z][a-z]{3,}", p) for p in parts):
                    strings += [p for p in parts if p not in strings and norm(p) in corpus]
        items.append({"item": it.item, "exact_strings": strings, "where": [{"file": by_id[i]["file"], "loc": by_id[i]["loc"], "fact_id": i} for i in fids[:MAX_LOCS]],
                      "n_distinct": len(strings), "risk_type": it.risk_type, "combined_with": it.combined_with, "rule_ids": rids,
                      "safe_replacement": it.safe_replacement, "action": it.action, "found_by": "LLM audit", "reason": it.reason})

    inventory = image_inventory(chunks, ledger, cfg, items)
    redaction = {"permitted_descriptor": rules_doc["parameters"].get("permitted_descriptor"),
                 "items": [{k: i[k] for k in ("item", "exact_strings", "safe_replacement", "action", "rule_ids", "risk_type", "combined_with")}
                           | {"redact_input": i.get("redact_input", True)} for i in items],
                 "forbidden_strings": sorted({s for i in items for s in i["exact_strings"]
                                              if i["action"] != "generalise" or i["found_by"] == "LLM audit"
                                              or i.get("category") in ("capacity_or_size", "location", "commercial_contract", "network_internal")}),
                 "blocked_images": [i["file"] for i in inventory if i["verdict"].startswith("BLOCKED")]}
    write_json(run_dir / "redaction_map.json", redaction)
    write_json(run_dir / "exposure_items.json", items)
    (run_dir / "outputs").mkdir(exist_ok=True)
    (run_dir / "outputs" / "exposure_report.md").write_text(render(items, inventory, rules, by_id), encoding="utf-8")
    add_refusals(run_dir, "exposure", dropped)
    log_stage(run_dir, "exposure", n_items=len(items), n_pattern_items=sum(1 for i in items if i["found_by"] == "pattern scan"),
              n_dropped=len(dropped), prompt_version=llm.prompt_version("exposure"))
    return {"items": items, "inventory": inventory, "dropped": dropped}


def _clauses(rids: list[str], rules: dict) -> str:
    return "; ".join(f"{rules[r]['clause']}" for r in rids[:5]) or "-"


def render(items: list[dict], inventory: list[dict], rules: dict, by_id: dict) -> str:
    direct = [i for i in items if i["risk_type"] == "direct"]
    combo = [i for i in items if i["risk_type"] == "combination"]
    L = ["# Exposure report", "",
         f"{len(items)} items: {len(direct)} direct identifiers and {len(combo)} combination (mosaic) risks. Direct items are "
         "found by a pattern/metadata scan or by an LLM audit that must cite ledger facts and contract rules. A detail that is "
         "safe alone can name the client in combination with others plus public information, so combinations are listed "
         "separately. Rule column: contract clause behind the item (rules.json).", "", CITE_LEGEND, "",
         "## Items", "", "| # | Item | Where found | Risk | Combined with | Contract clause | Safe replacement | Action |", "|---|---|---|---|---|---|---|---|"]
    for n, i in enumerate(items, 1):
        where = "<br>".join(f"`{w['file']}` {w['loc']}" + (f" [{w['fact_id']}]" if w.get("fact_id") else "") for w in i["where"][:3])
        if len(i["where"]) > 3:
            where += f"<br>(+{len(i['where']) - 3} more)"
        ex = ", ".join(f"`{s}`" for s in i["exact_strings"][:4]) + (f" (+{len(i['exact_strings']) - 4} more)" if len(i["exact_strings"]) > 4 else "")
        L.append(f"| {n} | **{i['item']}**{': ' + ex if ex else ''} | {where} | {i['risk_type']} | {'; '.join(i['combined_with']) or '-'} | "
                 f"{_clauses(i['rule_ids'], rules)} | {(i['safe_replacement'] or 'remove it (no replacement)').replace('|', '/')} | {i['action']} |")
    L += ["", "## Media inventory (existing images)", "",
          "No existing image may be used in the case study; new assets are drawn from verified numbers only.", "",
          "| File | Verdict | Why |", "|---|---|---|"]
    for v in inventory:
        L.append(f"| `{v['file']}` | {v['verdict']} | {'<br>'.join(r.replace('|', '/') for r in v['reasons'][:8])} |")
    if combo:
        L += ["", "## Combination (mosaic) risks", ""]
        for i in combo:
            L.append(f"- **{i['item']}** together with: {', '.join(i['combined_with']) or 'other kept items'}. {i['reason']} "
                     f"-> {i['safe_replacement']} ({i['action']}).")
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A6 Exposure auditor -> exposure_report.md + redaction_map.json")
    ap.add_argument("--run-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    res = run(args.run_dir)
    print(f"{len(res['items'])} items ({sum(1 for i in res['items'] if i['found_by'] == 'pattern scan')} from the pattern scan); {len(res['dropped'])} dropped")
    for i in res["items"]:
        print(f"  [{i['risk_type'][:4]}] {i['item']}: {', '.join(i['exact_strings'][:3])[:70]} -> {i['action']} ({i['found_by']})")
    for v in res["inventory"]:
        print("  IMG", v["file"], v["verdict"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
