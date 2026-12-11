"""A7 Writer: approved facts + results -> drafts/case_study.md (three views) and drafts/champion_note.md.

The writer never sees a client name or any excluded fact: identifying strings are replaced first (engine/redact.py). It
writes sentences with citations; code checks that every quoted person's words really occur in the cited fact. The claim
verifier (A10) then removes anything unsupported before the pack can reach a human gate.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from engine import gates, llm
from engine.ledger import norm, read_ledger
from engine.redact import OMITTED, build_replacements, is_excluded, load_writer_config, redact
from engine.runio import add_refusals, log_stage
from engine.schemas import WriterOutput, WView
from engine.verify import _QUOTE, split_sentences

SKIP_VERIFIED_BY = {"exif", "vision", "table_header"}


def _display(m: dict) -> str | None:
    if m.get("headline"):
        return m["headline"]["display"]
    if m.get("entry"):
        return m["entry"]["display"]
    if m.get("cited"):
        return f"{m['cited']['value']:g} {m['cited']['unit']}".strip()
    return None


def build_payload(run_dir: Path) -> tuple[dict, dict[str, str]]:
    """-> (payload for the LLM, {fact_id: redacted quote} used to check verbatim quotes)."""
    cfg = load_writer_config()
    rm = json.loads((run_dir / "redaction_map.json").read_text(encoding="utf-8"))
    rules = json.loads((run_dir / "rules.json").read_text(encoding="utf-8"))
    cards = json.loads((run_dir / "results_cards.json").read_text(encoding="utf-8"))
    repl = build_replacements(rm)
    R = lambda t: redact(t, repl) if t else t  # noqa: E731

    facts, quotes = [], {}
    for f in read_ledger(run_dir):
        if (f.get("verified_by") in SKIP_VERIFIED_BY or f["status"] != "current" or f.get("refuse_claim") or is_excluded(f, cfg, writer=True)):
            continue
        claim = R(f["claim"])
        if claim.count(OMITTED) > 1:
            continue
        quotes[f["fact_id"]] = R(f["quote"])
        facts.append({"fact_id": f["fact_id"], "date": f["date"], "type": f["type"], "actor": R(f["actor"]), "claim": claim,
                      "quote": quotes[f["fact_id"]], "source_type": f["source_type"], "assumption": bool(f.get("assumption"))})

    results, calcs, refused_topics = [], [], []
    for c in cards:
        if c["claim_status"] in ("refused", "context_only"):   # never presented as a result
            refused_topics.append(R(c["title"]) + (" (context only, not a result)" if c["claim_status"] == "context_only" else ""))
            continue
        meas = []
        for m in c["measurements"]:
            if m.get("headline"):          # the signed figure is the headline; the recalculation stays a working note
                meas.append({"role": m["role"], "label": R(m["label"]), "calc_id": None, "display": m["headline"]["display"],
                             "cited_fact_id": m["headline"]["fact_id"]})
                continue
            if m.get("signed_mismatch"):   # a calculation that does not reproduce the signed figure may not be quoted
                continue
            meas.append({"role": m["role"], "label": R(m["label"]), "calc_id": m["calc_id"], "display": _display(m),
                         "cited_fact_id": m["cited_fact_id"]})
            if m["entry"]:
                calcs.append({"calc_id": m["calc_id"], "display": m["entry"]["display"]})
        for d in c["derived"]:
            calcs.append({"calc_id": d["calc_id"], "display": d["display"]})
        results.append({"kpi_id": c["kpi_id"], "title": R(c["title"]), "definition": R(c["definition"]), "status": c["status"],
                        "target": R(c["target_text"]), "definition_fact_ids": c["definition_fact_ids"],
                        "target_fact_ids": c["target_fact_ids"], "status_fact_ids": c["status_fact_ids"],
                        "claim_status": c["claim_status"], "measurements": meas,
                        "derived": [{"calc_id": d["calc_id"], "display": d["display"]} for d in c["derived"]],
                        "caveat": R(c["caveat"]), "assumption": c["assumption"],
                        "contributors": [{"text": R(k["text"]), "fact_ids": k["fact_ids"]} for k in c["contributors"]]})
    payload = {"descriptor": rules["parameters"].get("permitted_descriptor"),
               "facts": facts, "results": results, "calcs": calcs, "refused_topics": refused_topics, "readers": cfg["readers"]}
    return payload, quotes


_ID = r"(?:F-\d{4}|C-[A-Za-z0-9_.-]+)"
_ANY = rf"(?:{_ID}|[A-Z]{{1,4}}\d+)"
_INLINE = re.compile(rf"[(\[]\s*({_ANY}(?:\s*[,;]\s*{_ANY})*)\s*[)\]]")


def normalize_citations(text: str, cites: list[str], valid: set[str] | None) -> tuple[str, list[str], list[str]]:
    """Models sometimes write citations inside the text, "(F-0066, K1)". Turn each such group into a tag that stays with its
    own sentence, drop anything that is not a real fact/calc id, and return (text, extra cites to append, all ids used)."""
    def keep(ids):
        return [i for i in ids if re.fullmatch(_ID, i) and (valid is None or i in valid)]

    inline: list[str] = []

    def repl(m: re.Match) -> str:
        ids = keep(re.split(r"\s*[,;]\s*", m.group(1)))
        inline.extend(ids)
        return f"[{', '.join(ids)}]" if ids else ""

    text = _INLINE.sub(repl, text)
    extra = [c for c in dict.fromkeys(keep(cites)) if c not in inline]
    return re.sub(r" {2,}", " ", text).strip(), extra, list(dict.fromkeys(inline + extra))


def scrub_jargon(text: str) -> str:
    """Rewrite document jargon (config scrub_publish) so a good sentence is not lost to the verifier's jargon ban."""
    cfg = load_writer_config()
    for rule in cfg.get("scrub_publish", []) + cfg.get("scrub_publish_extra", []):
        text = re.sub(rule["regex"], rule["repl"], text, flags=re.IGNORECASE)
    return re.sub(r" {2,}", " ", text).strip()


def render_view(view: WView, quotes: dict[str, str], level: str, rejected: list[dict], valid: set[str] | None = None,
                out_repl: list | None = None, reader: str | None = None) -> list[str]:
    out = [f"{level} {'For the ' + reader + ': ' if reader else ''}{view.title}", ""]   # each version says which reader it is for
    limits = load_writer_config().get("quote_limits", {})
    quota, max_words = int(limits.get("per_view", 1)), int(limits.get("max_words", 20))
    for b in view.blocks:
        if b.heading:
            out += [f"{level}# {b.heading}", ""]
        rows = []
        for it in b.items:
            text, extra, used = normalize_citations(redact(scrub_jargon(it.text.strip()), out_repl or []), it.cites, valid)
            if it.quote and (it.quote.lstrip().startswith("|") or " | " in it.quote):
                rejected.append({"item": text[:100], "reason": "quote is a table row, not words a person said (removed)"})
                it = it.model_copy(update={"quote": None})
            field = None
            if it.quote:
                if not any(norm(it.quote) in norm(quotes.get(c, "")) for c in used):
                    rejected.append({"item": text[:100], "reason": "quote is not a verbatim part of any cited fact (removed)"})
                else:
                    field = it.quote.strip()
            # client quotes: at most `quota` per reader version, each under `max_words` words; everything else in our own words
            inline = [m.group(1) for m in _QUOTE.finditer(text)]
            field_is_new = bool(field) and not any(norm(field) in norm(p) for p in inline)   # the writer may have quoted it inline already
            passages = inline + ([field] if field_is_new else [])
            if passages:
                if quota > 0 and len(passages) == 1 and len(passages[0].split()) < max_words:
                    quota -= 1
                    if field_is_new:
                        text += f" “{field}”"
                elif inline:           # the quote is part of the sentence: the whole item goes (the writer must paraphrase)
                    rejected.append({"item": text[:100], "reason": f"client quote limit ({limits.get('per_view', 1)} per version, under {max_words} words): item removed"})
                    continue
                else:                  # the item is already in our own words: only the quote is left out
                    rejected.append({"item": text[:100], "reason": f"client quote limit ({limits.get('per_view', 1)} per version, under {max_words} words): quote left out"})
            if it.assumption and "ASSUMED" not in text:   # label inside the sentence, before its final full stop
                text = text[:-1] + " (ASSUMED)." if text.endswith(".") else text + " (ASSUMED)"
            tag = f" [{', '.join(extra)}]" if extra else ""
            if b.kind == "table":
                rows.append(f"| {(it.label or '').replace('|', '/')} | {text.replace('|', '/')}{tag} |")
                continue
            # an item's citations support each sentence of the item (the verifier still checks every sentence's figures)
            tagged = " ".join(sn if (re.search(r"\[(?:F-|C-)", sn) or not tag) else sn + tag for sn in split_sentences(text))
            if b.kind == "bullets":
                out.append(f"- {tagged}")
            else:
                out += [tagged, ""]
        if b.kind == "table":
            out += ["| Item | Evidence |", "|---|---|", *rows, ""]
        elif b.kind == "bullets":
            out.append("")
    return out


def view_check_failures(texts: dict[str, str], checks: list[dict]) -> list[dict]:
    """Configured checks on the finished versions: when a version's text matches `when`, every `require` pattern must match too."""
    failed = []
    for ck in checks:
        for view in ck["views"]:
            text = texts.get(view, "")
            if (ck.get("when") is None or re.search(ck["when"], text, re.IGNORECASE)) and (missing := [r for r in ck["require"] if not re.search(r, text, re.IGNORECASE)]):
                failed.append({"item": f"{view} version", "reason": f"view check '{ck['name']}': missing {missing}"})
    return failed


def run(run_dir: Path) -> dict:
    gates.require_h1(run_dir, "writer")
    payload, quotes = build_payload(run_dir)
    out = llm.call_json("writer", WriterOutput, payload, run_dir)
    rejected: list[dict] = []
    valid = set(quotes) | {c["calc_id"] for c in payload["calcs"]}
    out_repl = build_replacements(json.loads((run_dir / "redaction_map.json").read_text(encoding="utf-8")), stage="output")
    (run_dir / "drafts").mkdir(exist_ok=True)
    case, texts = ["# Case study", ""], {}
    for name, view in (("gatekeeper", out.gatekeeper), ("user", out.user), ("buyer", out.buyer)):
        texts[name] = render_view(view, quotes, "##", rejected, valid, out_repl, reader=name)
        case += texts[name]
    (run_dir / "drafts" / "case_study.md").write_text("\n".join(case), encoding="utf-8")
    champion = render_view(out.champion, quotes, "#", rejected, valid, out_repl)
    (run_dir / "drafts" / "champion_note.md").write_text("\n".join(champion), encoding="utf-8")
    failed_checks = view_check_failures({k: "\n".join(v) for k, v in {**texts, "champion": champion}.items()}, load_writer_config().get("view_checks", []))
    rejected += failed_checks
    notes = ["# Writer notes (internal, not published)", ""]
    for name in ("gatekeeper", "user", "buyer", "champion"):
        v = getattr(out, name)
        notes += [f"## {name}", f"- Silent question: {v.silent_question}", f"- Fear and how it is answered: {v.fear_answered}", ""]
    notes += ["## Left out by the writer", *[f"- {r}" for r in out.refused]]
    if failed_checks:
        notes += ["", "## View checks that failed (the draft needs another pass)", *[f"- {f['item']}: {f['reason']}" for f in failed_checks]]
    (run_dir / "writer_notes.md").write_text("\n".join(notes), encoding="utf-8")
    add_refusals(run_dir, "writer", rejected)
    log_stage(run_dir, "writer", n_facts_shown=len(payload["facts"]), n_calcs=len(payload["calcs"]), n_rejected=len(rejected),
              n_view_checks_failed=len(failed_checks), prompt_version=llm.prompt_version("writer"))
    return {"facts_shown": len(payload["facts"]), "rejected": rejected}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A7 Writer: facts + results -> drafts/case_study.md, champion_note.md")
    ap.add_argument("--run-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    res = run(args.run_dir)
    print(f"writer saw {res['facts_shown']} facts; {len(res['rejected'])} quotes removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
