"""A9 Approval packager: verified case study + results -> drafts/approval_message.md and drafts/approval_sheet.md.

The LLM writes only the short message, the options wording and the plain change log (all cited). Code assembles the rest so
that it is exact: the reply date (business-day calculator, logged in calc_log.json), the exact text proposed for publication
(copied byte for byte from the verified case study), the table of every number with its source, and the media list.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

from engine import gates, llm
from engine.calc import Calculator
from engine.ledger import fact_text, numbers_in, read_ledger
from engine.redact import is_excluded, load_writer_config
from engine.runio import log_stage
from engine.schemas import AItem, ApprovalTextOutput

SKIP_VERIFIED_BY = {"exif", "vision", "table_header"}
CITE = lambda ids: f" [{', '.join(ids)}]" if ids else ""  # noqa: E731


def fact_for_rule(ledger: list[dict], rules: list[dict], category: str, number: int | None = None) -> str | None:
    """The ledger fact in the same source passage as the contract rule of this category (optionally containing `number`)."""
    for r in rules:
        if r["category"] != category:
            continue
        for f in ledger:
            if f["chunk_id"] == r["chunk_id"] and (number is None or float(number) in numbers_in(fact_text(f))):
                return f["fact_id"]
    return None


def _payload(run_dir: Path, ledger: list[dict], rules_doc: dict, today: date) -> dict:
    cfg = load_writer_config()
    conflicts = json.loads((run_dir / "conflicts.json").read_text(encoding="utf-8"))["conflicts"]
    by_id = {f["fact_id"]: f for f in ledger}
    facts = [{"fact_id": f["fact_id"], "date": f["date"], "type": f["type"], "actor": f["actor"], "claim": f["claim"],
              "quote": f["quote"], "source_type": f["source_type"]} for f in ledger   # the quote: summaries can drop a name or a date
             if f.get("verified_by") not in SKIP_VERIFIED_BY and f["status"] == "current" and not f.get("refuse_claim")
             and not is_excluded(f, cfg)]
    refused = []
    for c in conflicts:
        if c["claim_to_refuse"]:
            for lid in c["losers"]:
                refused.append({"fact_id": lid, "claim": by_id[lid]["claim"], "why_refused": c["reason"], "conflict": c["conflict_id"]})
    # result cards the metrics analyst refused (rare-event counts, money that was not measured, mixed methods): removed claims too
    cards_path = run_dir / "results_cards.json"
    for card in json.loads(cards_path.read_text(encoding="utf-8")) if cards_path.exists() else []:
        if card.get("claim_status") == "refused":
            ids = [i for i in card.get("definition_fact_ids", []) if i in by_id]
            if ids and not any(r["fact_id"] in ids for r in refused):
                refused.append({"fact_id": ids[0], "claim": card["title"] + ": " + by_id[ids[0]]["claim"], "why_refused": card.get("refusal_reason") or "",
                                "conflict": card["kpi_id"]})
    claims = json.loads((run_dir / "claims.json").read_text(encoding="utf-8")).get("case_study.md", [])
    mf = run_dir / "outputs" / "media" / "media_manifest.json"
    return {"descriptor": rules_doc["parameters"].get("permitted_descriptor"), "parameters": rules_doc["parameters"], "facts": facts,
            "refused_facts": refused, "claims_summary": [{"text": c["text"], "cites": c["cites"]} for c in claims],
            "media": json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else [], "today": today.isoformat()}


def _lines(items: list[AItem], bullet: bool = False) -> list[str]:
    return [f"{'- ' if bullet else ''}{i.text.strip()}{CITE(i.cites)}" + ("" if bullet else "\n") for i in items]


def _sources(cites: list[str], by_id: dict, calcs: dict) -> str:
    out = []
    for c in cites:
        if c in by_id:
            out.append(f"`{by_id[c]['file']}:{by_id[c]['loc'].replace('line ', '')}`")
        elif c in calcs:
            out.append(f"calculation `{c}`")
    return ", ".join(out)


def assemble(run_dir: Path, text: ApprovalTextOutput, ledger: list[dict], rules_doc: dict, today: date) -> tuple[str, str]:
    by_id = {f["fact_id"]: f for f in ledger}
    n_days = rules_doc["parameters"].get("review_business_days")
    if not n_days:
        raise ValueError("the contract gives no review period: the reply date cannot be set (fail closed)")
    calc = Calculator(Path("."), run_dir, facts=by_id)
    reply = calc.business_days("C-reply-date", today.isoformat(), int(n_days))
    rule_fact = fact_for_rule(ledger, rules_doc["rules"], "review_period", n_days)
    reply_line = (f"Please reply by {reply['display']}, which is {n_days} business days after you receive this complete pack, "
                  f"as the contract requires. [C-reply-date{', ' + rule_fact if rule_fact else ''}]")
    calcs = {c["calc_id"]: c for c in calc.log}

    msg = [f"# {text.subject}", "", *_lines(text.recipients, bullet=True), "", *_lines(text.opening), "",
           "## Why a yes is good for you", "", *_lines(text.benefits, bullet=True), "", "## What we ask", "", *_lines(text.ask),
           reply_line, ""]

    case = (run_dir / "outputs" / "case_study.md").read_text(encoding="utf-8")
    annex = ["#" + ln if ln.startswith("#") else ln for ln in case.splitlines()]          # demote headings under the annex heading
    claims = json.loads((run_dir / "claims.json").read_text(encoding="utf-8")).get("case_study.md", [])
    def flat(t: str) -> str:   # a table-row claim "| Item | text |" reads "Item: text" in the numbers table
        return re.sub(r"^\|\s*|\s*\|\s*$", "", t).replace(" | ", ": ")

    rows = [f"| {flat(c['text']).replace('|', '/')}{CITE(c['cites'])} | {_sources(c['cites'], by_id, calcs)} |" for c in claims if c["numbers"]]
    refused = [f for f in ledger if f.get("refuse_claim")]

    def change_cites(c) -> list[str]:
        """In a change log the cited fact is the claim that was removed: add the refused fact whose figures the item mentions."""
        nums = numbers_in(c.changed + " " + c.why, words=False)
        extra = [f["fact_id"] for f in refused if nums & {abs(n["v"]) for n in f["numbers"]} and f["fact_id"] not in c.cites]
        return list(c.cites) + extra

    def label_estimate(changed: str, ids: list[str]) -> str:
        """Say a removed figure was an estimate only when it was: every cited source that carries figures is an estimate. (A removed
        claim that mixed real measurements is not an estimate, and the verifier does not ask for ASSUMED on a named, removed claim.)"""
        with_nums = [by_id[i] for i in ids if i in by_id and by_id[i]["numbers"]]
        est = with_nums and all(f.get("assumption") for f in with_nums)
        return changed if "ASSUMED" in changed or not est else changed + " (the removed figure was an estimate, ASSUMED)"

    changes = [f"| {label_estimate(c.changed, change_cites(c)).replace('|', '/')}{CITE(change_cites(c))} | {c.why.replace('|', '/')} |" for c in text.change_log]
    manifest = run_dir / "outputs" / "media" / "media_manifest.json"
    media = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
    def media_label(m: dict) -> str:
        est = any(by_id[i].get("assumption") for i in m.get("cites", []) if i in by_id) or any(i in calcs and "ASSUMED" in calcs[i].get("display", "") for i in m.get("cites", []))
        return m.get("label", "") + (" (contains an ASSUMED figure)" if est and "ASSUMED" not in m.get("label", "") else "")

    media_rows = [f"| `{m['file']}` | {m['title'].replace('|', '/')}{CITE(m.get('cites', []))} | {media_label(m)} |" for m in media]

    sheet = ["# Approval sheet", "", "## Your decision (tick one)", "", *_lines(text.options, bullet=True), "",
             "## Reply by", "", reply_line, "", "## What we changed and why", "", "| What we changed | Why |", "|---|---|", *changes, "",
             "## Withdrawal", "", *_lines(text.withdrawal), "",
             "## Every number and where it comes from", "", "| Statement | Source |", "|---|---|", *rows, "",
             "## Annex A: the exact text proposed for publication", "", *annex, "",
             "## Annex B: media in the pack", "", "| File | What it is | Label |", "|---|---|---|", *media_rows, ""]
    return "\n".join(msg), "\n".join(sheet)


def run(run_dir: Path, library: Path | None = None, today: date | None = None) -> dict:
    gates.require_h1(run_dir, "approval packager")
    today = today or date.today()
    if not (run_dir / "outputs" / "case_study.md").exists() or not (run_dir / "claims.json").exists():
        raise FileNotFoundError("the verified case study is needed first: run the writer and the claim verifier")
    ledger = read_ledger(run_dir)
    rules_doc = json.loads((run_dir / "rules.json").read_text(encoding="utf-8"))
    out = llm.call_json("approval", ApprovalTextOutput, _payload(run_dir, ledger, rules_doc, today), run_dir)
    message, sheet = assemble(run_dir, out, ledger, rules_doc, today)
    (run_dir / "drafts").mkdir(exist_ok=True)
    (run_dir / "drafts" / "approval_message.md").write_text(message, encoding="utf-8")
    (run_dir / "drafts" / "approval_sheet.md").write_text(sheet, encoding="utf-8")
    log_stage(run_dir, "approval", reply_by=today.isoformat(), prompt_version=llm.prompt_version("approval"))
    return {"refused": out.refused}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A9 Approval packager -> drafts/approval_message.md, approval_sheet.md")
    ap.add_argument("--run-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    run(args.run_dir)
    print("approval drafts written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
