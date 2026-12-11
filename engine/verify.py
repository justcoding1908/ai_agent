"""A10 Claim verifier (deterministic code, no LLM): drafts/ -> outputs/ with every unsupported sentence deleted and logged.

A sentence survives only if ALL of these hold:
  1. it cites at least one ledger fact ([F-0123]) or calculation ([C-K1-final]) that exists;
  2. it does not match a refused claim (a loser flagged claim_to_refuse by the reconciler), cited or not;
  3. it does not cite a superseded/disputed fact without also citing the fact that replaced it;
  4. every number in it occurs in a cited fact or in a cited calculation's displayed result (the verifier string-matches digits);
  5. it carries the word ASSUMED when it rests on an estimate;
  6. it contains none of the strings in redaction_map.json (publishable profile only).
Survivors keep their citation as a hidden HTML comment. Everything removed goes to refusal_log.json with the reason.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from engine import gates
from engine.ledger import fact_text, numbers_in, read_ledger, unsupported_numbers
from engine.runio import add_refusals, log_stage, write_json

ID = r"(?:F-\d{4}|C-[A-Za-z0-9_.-]+)"
TAG = re.compile(rf"\[({ID}(?:\s*[,;]\s*{ID})*)\]")
CITE_COMMENT = re.compile(r"<!--\s*cites:\s*([^>]*?)\s*-->")  # the form verified output uses: verifying twice is safe
CODE_SPAN = re.compile(r"`[^`]*`")  # file names, line numbers and calc ids in backticks are references, not claims


def _cites_of(text: str) -> list[str]:
    ids = [i.strip() for m in TAG.findall(text) + CITE_COMMENT.findall(text) for i in re.split(r"[,;]", m)]
    return list(dict.fromkeys(i for i in ids if i))


def _strip_cites(text: str) -> str:
    return CITE_COMMENT.sub("", TAG.sub("", text))
_STOP = set("the a an of to in and or for with on at by is was are were from as that this it its be has have had".split())


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", s.lower()) if w not in _STOP}


def _writer_config() -> dict:
    import yaml

    return yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "writer.yaml").read_text(encoding="utf-8"))


def _banned_patterns() -> list[str]:
    cfg = _writer_config()
    return cfg.get("banned_publish_patterns", []) + cfg.get("banned_publish_extra", [])


_QUOTE = re.compile(r"[“\"]([^”\"]{15,})[”\"]")
_DEFAULT_GENERIC = {"plant", "team", "member", "person", "staff", "someone", "observed", "noted", "reported", "said", "remarked", "stated",
                    "explained", "commented", "after", "before", "when", "while", "with", "from", "that", "this", "their", "there", "work", "crew",
                    "crews", "workers", "worker", "user", "users", "also", "later", "then", "first", "still", "added", "wrote", "told"}


def _stem4(w: str) -> str:
    return w[:-1] if w.endswith("s") and len(w) > 4 else w


def quote_issue(body: str, cites: list[str], ctx: "Context") -> str | None:
    """A quoted passage must come from a source we may quote, and the role it is attributed to must be one the cited fact supports."""
    m = _QUOTE.search(body)
    if not m:
        return None
    for q in _QUOTE.finditer(body):
        if len(q.group(1).split()) >= ctx.quote_max_words:
            return f"a quotation of {len(q.group(1).split())} words: client staff are never quoted at length (under {ctx.quote_max_words} words)"
    facts = [ctx.facts[i] for i in cites if i in ctx.facts]
    if any(f["source_type"] in ctx.no_quote_types for f in facts):
        return "quotes from a chat-group export are not used (vernacular wording that can identify people or crews)"
    lead = {_stem4(t) for t in re.findall(r"[a-z]{4,}", body[: m.start()].lower())} - {_stem4(g) for g in ctx.generic_words}
    if lead:
        support = {_stem4(t) for f in facts for t in re.findall(r"[a-z]{4,}", f"{f['claim']} {f['quote']} {f.get('actor') or ''}".lower())}
        if not lead & support:
            return f"the quote is attributed to a role the cited fact does not support: {sorted(lead)}"
    return None


class Context:
    """Everything the verifier checks a sentence against."""

    def __init__(self, ledger: list[dict], calc_log: list[dict], conflicts: dict | None, forbidden: list[str],
                 banned: list[str] | None = None, unusable: set[str] | None = None):
        self.unusable = set(unusable or ())   # calc ids of refused / context-only cards and values that missed the signed source
        wcfg = _writer_config()
        self.banned = banned if banned is not None else _banned_patterns()  # document jargon that must not reach readers
        self.no_quote_types = set(wcfg.get("no_quote_source_types", []))
        self.quote_max_words = int(wcfg.get("quote_limits", {}).get("max_words", 20))
        self.generic_words = set(wcfg.get("attribution_generic_words", _DEFAULT_GENERIC))
        self.facts = {f["fact_id"]: f for f in ledger}
        self.calcs = {c["calc_id"]: c for c in calc_log}
        self.forbidden = [s for s in forbidden if len(s.strip()) > 1]
        self.conflicts_of: dict[str, list[dict]] = {}  # a fact can lose in several conflicts
        for c in (conflicts or {}).get("conflicts", []):
            for lid in c["losers"]:
                if c["claim_to_refuse"]:
                    self.conflicts_of.setdefault(lid, []).append(c)
        self.refused = [f for f in ledger if f.get("refuse_claim") and f["numbers"]]

    def conflict_for(self, fact_id: str, sentence: str) -> dict | None:
        """The conflict that explains why this fact is refused, judged by how much it overlaps the sentence."""
        cs = self.conflicts_of.get(fact_id, [])
        w = _words(sentence)
        return max(cs, key=lambda c: len(w & _words(c["topic"] + " " + c["reason"])), default=None)

    @classmethod
    def from_run(cls, run_dir: Path) -> "Context":
        j = lambda n, d: json.loads((run_dir / n).read_text(encoding="utf-8")) if (run_dir / n).exists() else d  # noqa: E731
        return cls(read_ledger(run_dir), j("calc_log.json", []), j("conflicts.json", None),
                   j("redaction_map.json", {}).get("forbidden_strings", []), unusable=set(j("unusable_calcs.json", [])))


def _forbidden_hit(text: str, forbidden: list[str]) -> str | None:
    for s in forbidden:
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])", text, re.IGNORECASE):
            return s
    return None


def _refused_claim_match(text: str, ctx: Context) -> tuple[dict, str] | None:
    """A sentence that restates a refused claim (same figures) is refused whatever it cites."""
    nums, words = numbers_in(TAG.sub(" ", text)), _words(text)
    best, best_score = None, (0, 0)
    for f in ctx.refused:
        fnums = {abs(n["v"]) for n in f["numbers"]}
        shared, overlap = len(nums & fnums), len(words & _words(f["claim"]))
        both = shared >= 2
        single = len(fnums) == 1 and fnums <= nums and overlap / max(len(_words(f["claim"])), 1) >= 0.5
        if (both or single) and (shared, overlap) > best_score:
            best, best_score = f, (shared, overlap)
    return (best, "") if best else None


def check_sentence(text: str, ctx: Context, *, heading: bool = False, allow_refused: bool = False, check_names: bool = True) -> tuple[bool, str, list[str]]:
    """-> (ok, reason, cited ids)."""
    cites = _cites_of(text)
    body = _strip_cites(text)
    if check_names and (hit := _forbidden_hit(body, ctx.forbidden)):
        return False, f"contains an identifying string that the exposure audit forbids: {hit!r}", cites
    if check_names:
        for pat in ctx.banned:
            if m := re.search(pat, body, re.IGNORECASE):
                return False, f"uses document jargon a reader should not see: {m.group(0)!r}", cites
    if heading:
        return True, "", cites
    if check_names and (why := quote_issue(body, cites, ctx)):
        return False, why, cites
    if not allow_refused and (m := _refused_claim_match(body, ctx)):
        f = m[0]
        c = ctx.conflict_for(f["fact_id"], body)
        why = (f"restates a refused claim ({f['fact_id']}); {c['conflict_id']} ({c['kind']}): {c['topic']}. {c['reason']}" if c
               else f"restates a refused claim ({f['fact_id']})")
        return False, why, cites
    if not cites:
        return False, "no ledger citation: every sentence must cite a fact or calculation", cites
    unknown = [i for i in cites if i not in ctx.facts and i not in ctx.calcs]
    if unknown:
        return False, f"cites ids that do not exist: {unknown}", cites
    if not allow_refused and (bad := [i for i in cites if i in ctx.unusable]):
        return False, f"cites a calculation that is not a usable result (refused, context only, or it did not match the signed source): {bad}", cites
    support = ""
    for i in cites:
        if i in ctx.facts:
            f = ctx.facts[i]
            if f.get("refuse_claim") and not allow_refused:
                c = ctx.conflict_for(i, body)
                return False, f"cites a refused claim {i}" + (f": {c['reason']}" if c else ""), cites
            if f["status"] in ("superseded", "disputed") and f.get("superseded_by") not in cites and not allow_refused:
                return False, f"cites {f['status']} fact {i}; cite its replacement {f.get('superseded_by')} instead", cites
            support += " " + fact_text(f)
        else:
            support += " " + ctx.calcs[i]["display"]
    if bad := unsupported_numbers(CODE_SPAN.sub(" ", body), support):
        return False, f"numbers not found in the cited facts or calculations: {bad}", cites
    # an estimate presented as a fact needs ASSUMED; naming a removed (refused) claim in a client-addressed change log does not
    if re.search(r"\d", body) and "ASSUMED" not in body and estimate_figures_used(body, cites, ctx, allow_refused):
        return False, "rests on an estimate but is not labelled ASSUMED", cites
    return True, "", cites


def estimate_figures_used(body: str, cites: list[str], ctx, allow_refused: bool = False) -> bool:
    """Does a figure in the sentence come from an estimate? Estimates are cited facts marked assumption, and calculations whose
    inputs name such a fact. A sentence that cites an estimate only for context (none of its figures appear) is not an estimate;
    an estimate fact with no figures of its own is treated as covering the whole sentence (strict)."""
    est = [ctx.facts[i] for i in cites if i in ctx.facts and ctx.facts[i].get("assumption")
           and not (allow_refused and ctx.facts[i].get("refuse_claim"))]
    est_ids = {f["fact_id"] for f in ctx.facts.values() if f.get("assumption")}
    est_calcs = [ctx.calcs[i] for i in cites if i in ctx.calcs and any(fid in json.dumps(ctx.calcs[i].get("args", {})) for fid in est_ids)]
    if not est and not est_calcs:
        return False
    if any(not f["numbers"] for f in est):
        return True
    nums = numbers_in(CODE_SPAN.sub(" ", body))
    est_nums = {abs(n["v"]) for f in est for n in f["numbers"]} | {v for c in est_calcs for v in numbers_in(c["display"])}
    firm = set()                                          # the same figure also stated by a measured source does not count
    for i in cites:
        if i in ctx.facts and not ctx.facts[i].get("assumption"):
            firm |= numbers_in(fact_text(ctx.facts[i]))
        elif i in ctx.calcs and ctx.calcs[i] not in est_calcs:
            firm |= numbers_in(ctx.calcs[i]["display"])
    return bool(nums & (est_nums - firm))


_SPLIT = re.compile(r"(?<=[.!?])\s+(?!\[(?:F-|C-)|\(ASSUMED)(?=[A-Z0-9\"“(\[])|(?<=-->)\s+|(?<=\])\s+(?=[A-Z\"“])")  # never split a sentence from its tag; a sentence that follows a tag is its own unit
_QUOTED = re.compile(r"“[^”]*”|\"[^\"]*\"")


def split_sentences(text: str) -> list[str]:
    """Split into sentences, but never inside a quoted passage (a person's words stay with the sentence that cites them)."""
    held: list[str] = []

    def hold(m: re.Match) -> str:
        held.append(m.group(0))
        return f"\x01{len(held) - 1}\x01"

    parts = _SPLIT.split(_QUOTED.sub(hold, text))
    return [re.sub(r"\x01(\d+)\x01", lambda m: held[int(m.group(1))], p) for p in parts]


def verify_text(text: str, ctx: Context, *, profile: str = "publishable") -> tuple[str, list[dict], list[dict]]:
    """-> (clean text, refusals, claims). profile 'addressed' = text sent to the client: names allowed, refused claims may be named."""
    allow_refused, check_names = profile == "addressed", profile != "addressed"
    out, refusals, claims = [], [], []
    lines = text.splitlines()
    sep = re.compile(r"^\s*\|?\s*:?-{3,}")
    table_headers = {i for i in range(len(lines) - 1) if lines[i].strip().startswith("|") and sep.match(lines[i + 1])}
    for n, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("```") or re.fullmatch(r"<!--.*-->", s) or re.fullmatch(r"[-*_=|:\s]{3,}", s):
            out.append(line)
            continue
        if s.startswith("#") or n in table_headers:  # headings and table header rows are structure, not claims
            ok, why, _ = check_sentence(s, ctx, heading=True, check_names=check_names)
            if ok:
                out.append(line)
            else:
                refusals.append({"sentence": s, "reason": why})
            continue
        if s.startswith("|"):  # a table row is one unit
            units, prefix = [s], ""
        else:
            m = re.match(r"^(\s*(?:[-*+]|\d+[.)])\s+)", line)
            prefix = m.group(1) if m else ""
            units = split_sentences(line[len(prefix):].strip())
        kept = []
        for u in units:
            ok, why, cites = check_sentence(u, ctx, allow_refused=allow_refused, check_names=check_names)
            if ok and not re.sub(r"[\W_]+", "", _strip_cites(u)):  # a citation with no sentence is not a claim
                continue
            if ok:
                clean = _strip_cites(u).strip()
                clean = re.sub(r"\s+([.,;:])", r"\1", clean)
                clean = re.sub(r" {2,}", " ", clean)
                claims.append({"claim_id": f"CL-{len(claims) + 1:03d}", "text": clean, "cites": cites,
                               "numbers": sorted(numbers_in(clean)), "assumption": "ASSUMED" in clean, "status": "usable"})
                kept.append(f"{clean} <!-- cites: {', '.join(cites)} -->" if not s.startswith("|") else clean)
            else:
                refusals.append({"sentence": re.sub(r"\s+([.,;:])", r"\1", _strip_cites(u)).strip(), "reason": why, "cites": cites})
        if kept:
            if s.startswith("|"):  # keep the hidden citation inside the last cell so the table still renders
                row, cite = kept[0].rstrip(), f"<!-- cites: {', '.join(claims[-1]['cites'])} -->"
                out.append(row[:-1].rstrip() + f" {cite} |" if row.endswith("|") else f"{row} {cite}")
            else:
                out.append(prefix + " ".join(kept))
    return "\n".join(out) + "\n", refusals, claims


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(run_dir: Path, profiles: dict[str, str] | None = None) -> dict:
    """Verify every draft in drafts/ and write the survivors to outputs/. `profiles` maps file name -> profile."""
    gates.require_h1(run_dir, "claim verifier")
    ctx = Context.from_run(run_dir)
    drafts = run_dir / "drafts"
    (run_dir / "outputs").mkdir(exist_ok=True)
    verified, all_claims, total_removed = {}, {}, 0
    for path in sorted(drafts.glob("*.md")):
        text, refusals, claims = verify_text(path.read_text(encoding="utf-8"), ctx, profile=(profiles or {}).get(path.name, "publishable"))
        out = run_dir / "outputs" / path.name
        out.write_text(text, encoding="utf-8")
        verified[path.name] = sha256_file(out)
        all_claims[path.name] = claims
        total_removed += len(refusals)
        add_refusals(run_dir, f"verifier:{path.name}", refusals)
    write_json(run_dir / "verified.json", verified)
    write_json(run_dir / "claims.json", all_claims)
    log_stage(run_dir, "verify", files=sorted(verified), n_removed=total_removed,
              n_kept=sum(len(c) for c in all_claims.values()))
    return {"files": verified, "removed": total_removed, "claims": all_claims}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A10 Claim verifier: drafts/ -> outputs/")
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--addressed", nargs="*", default=[], help="draft files addressed to the client (names allowed)")
    args = ap.parse_args(argv)
    res = run(args.run_dir, {n: "addressed" for n in args.addressed})
    print(f"verified {sorted(res['files'])}; {res['removed']} sentences removed (see refusal_log.json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
