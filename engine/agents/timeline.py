"""A4 Timeline: ledger -> story_spine.md (output 1).

The LLM chooses and words the rows; code checks every cited fact exists, pins each date to a cited fact, rejects rows
whose text contains a number that no cited fact contains, and copies the source quote from the ledger itself (never from
the LLM), so every line points to its file and an exact quote.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date as _date
from pathlib import Path

from engine import llm
from engine.ledger import fact_text, read_ledger, unsupported_numbers
from engine.runio import CITE_LEGEND, add_refusals, log_stage
from engine.schemas import TimelineOutput

SKIP_VERIFIED_BY = {"exif", "vision", "table_header"}
COVERAGE_TYPES = {"asked", "scoped", "changed", "decided", "delivered", "incident"}


def _compact(f: dict) -> dict:
    return {"fact_id": f["fact_id"], "file": f["file"], "loc": f["loc"], "date": f["date"], "type": f["type"],
            "actor": f["actor"], "claim": f["claim"], "status": f["status"], "superseded_by": f["superseded_by"],
            "source_type": f["source_type"]}


def _cite(f: dict, width: int = 150) -> str:
    q = " ".join(f["quote"].split())
    q = q if len(q) <= width else q[: width - 1] + "…"
    return f'`{f["file"]}` {f["loc"]} [{f["fact_id"]}]: "{q}"'


def build_rows(out: TimelineOutput, by_id: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """A figure in a row's wording must occur in a cited fact or elsewhere in the same source passage (chunk)."""
    chunk_text: dict[str, str] = {}
    for f in by_id.values():
        chunk_text[f["chunk_id"]] = chunk_text.get(f["chunk_id"], "") + " " + fact_text(f)
    rows, refused = [], []
    for r in out.rows:
        ids = [i for i in r.fact_ids if i in by_id]
        if not ids:
            refused.append({"item": r.event, "reason": "no valid fact_id cited"})
            continue
        support = " ".join(chunk_text[c] for c in {by_id[i]["chunk_id"] for i in ids})
        bad = unsupported_numbers(" ".join(filter(None, [r.event, r.why, r.who_decided])), support)
        if bad:
            refused.append({"item": r.event, "reason": f"figures not in the cited facts: {bad}", "fact_ids": ids})
            continue
        dates = [by_id[i]["date"] for i in ids if by_id[i]["date"]]
        date = r.date if r.date in dates else (min(dates) if dates else None)
        # a day the cited facts name for the event wins over the date of a document that reported or announced it
        stated = {ev for i in ids if (ev := event_date(by_id[i])) and ev != by_id[i]["date"]}
        if len(stated) == 1:
            date = stated.pop()
        sup = r.superseded_by_fact if r.superseded_by_fact in by_id else None
        rows.append({"date": date, "event": r.event, "type": r.type, "who_decided": r.who_decided, "why": r.why,
                     "fact_ids": ids, "superseded_by": sup, "date_corrected": bool(r.date and date != r.date)})
    rows.sort(key=lambda x: (x["date"] is None, x["date"] or ""))
    return rows, refused


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:\s+(20\d\d))?\b", re.IGNORECASE)


def event_date(f: dict) -> str | None:
    """A fact's `date` is often the date of the document (a meeting, an email) while its text states when the thing actually
    happened ("came online on 18 August"). If the fact's own claim names exactly one day in the past relative to the document
    date, that day is the event date. Future days (plans, deadlines) keep the document date."""
    doc = f.get("date")
    if not doc:
        return None
    found = set()
    for m in _DAY_MONTH.finditer(f.get("claim") or ""):
        try:
            year = int(m.group(3) or doc[:4])
            d = _date(year, _MONTHS[m.group(2).lower()[:3]], int(m.group(1)))
        except ValueError:
            continue
        found.add(d.isoformat())
    if len(found) == 1 and (d := found.pop()) < doc:
        return d
    return doc


def display_date(d: str | None, facts: list[dict]) -> str:
    """'2026-02' (month) when the only source is a monthly record: a day the source never stated is not printed."""
    if d and d.endswith("-01") and facts and all(d not in f["quote"] and d[:7] in f["quote"] for f in facts):
        return f"{d[:7]} (month)"
    return d or "undated"


AUTO_TYPES = {"decided", "changed", "incident"}


def coverage_rows(by_id: dict[str, dict], rows: list[dict], max_rank: int = 3) -> list[dict]:
    """Deterministic completeness check: a current, dated decision / change / incident from a signed or recorded source (rank <= 3)
    that the model left off the spine is added, cited to its own fact and marked as added by the coverage check."""
    cited = {i for r in rows for i in r["fact_ids"]}
    return [{"date": event_date(f), "event": f["claim"], "type": f["type"], "who_decided": f["actor"] if f["type"] == "decided" else None, "why": None,
             "fact_ids": [f["fact_id"]], "superseded_by": None, "date_corrected": False, "auto": True}
            for f in by_id.values() if f["fact_id"] not in cited and f["status"] == "current" and f["date"] and f["type"] in AUTO_TYPES
            and f["source_rank"] <= max_rank and f.get("verified_by") == "quote_match"]


def render(rows: list[dict], by_id: dict[str, dict], as_of: str, today: str | None = None) -> str:
    today = today or _date.today().isoformat()
    out = ["# Project story spine", "",
           f"Dated timeline, first contact to today ({today}; the latest dated record in the library is {as_of}). Every row cites its "
           "source file, line and an exact quote copied from the file. Where a document reports an event that happened on an earlier "
           "day it names, the row carries the day of the event. Rows marked SUPERSEDED are kept on purpose: they show what was "
           "first promised and what replaced it.", "", CITE_LEGEND, "",
           "| Date | Event | Type | Who decided | Why | Source (file, line, quote) |", "|---|---|---|---|---|---|"]
    for r in rows:
        ev = r["event"].replace("|", "/") + (" *(added by the coverage check)*" if r.get("auto") else "")
        if r["superseded_by"]:
            ev += f" **SUPERSEDED** by [{r['superseded_by']}] ({by_id[r['superseded_by']]['file']})"
        src = "<br>".join(_cite(by_id[i]) for i in r["fact_ids"][:3]).replace("|", "/")
        out.append(f"| {display_date(r['date'], [by_id[i] for i in r['fact_ids']])} | {ev} | {r['type']} | {r['who_decided'] or ''} | "
                   f"{(r['why'] or '').replace('|', '/')} | {src} |")
    out.append(f"| {today} | Today: this run produced the case-study pack. Nothing has been published or sent; the pack waits for the two "
               f"internal approvals (H1, H2) and then for the client's review on the route the contract names. | delivered | | | "
               f"this run (`run_log.jsonl`, `approvals.jsonl`) |")
    return "\n".join(out) + "\n"


def run(run_dir: Path) -> dict:
    ledger = [f for f in read_ledger(run_dir) if f.get("verified_by") not in SKIP_VERIFIED_BY]
    by_id = {f["fact_id"]: f for f in ledger}
    as_of = max((f["date"] for f in ledger if f["date"]), default="unknown")
    out = llm.call_json("timeline", TimelineOutput, {"as_of": as_of, "facts": [_compact(f) for f in ledger]}, run_dir)
    rows, refused = build_rows(out, by_id)
    rows = sorted(rows + coverage_rows(by_id, rows), key=lambda x: (x["date"] is None, x["date"] or ""))
    (run_dir / "outputs").mkdir(exist_ok=True)
    (run_dir / "outputs" / "story_spine.md").write_text(render(rows, by_id, as_of), encoding="utf-8")
    add_refusals(run_dir, "timeline", refused)
    cited = {i for r in rows for i in r["fact_ids"]}
    uncovered = [f["fact_id"] for f in ledger if f["type"] in COVERAGE_TYPES and f["fact_id"] not in cited
                 and f["status"] == "current"]
    log_stage(run_dir, "timeline", n_rows=len(rows), n_refused=len(refused), n_uncovered_key_facts=len(uncovered),
              prompt_version=llm.prompt_version("timeline"))
    return {"n_rows": len(rows), "refused": refused, "uncovered": uncovered}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A4 Timeline: ledger -> story_spine.md")
    ap.add_argument("--run-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    res = run(args.run_dir)
    print(f"{res['n_rows']} rows; {len(res['refused'])} rows refused; {len(res['uncovered'])} key facts not on the spine")
    for r in res["refused"]:
        print("  refused:", r["item"][:80], "|", r["reason"][:100])
    return 0


if __name__ == "__main__":
    sys.exit(main())
