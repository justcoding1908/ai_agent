"""A5 Metrics analyst: ledger + raw tables -> results_sheet.md (output 2) + calc_log.json.

The LLM reads the signed definitions, selects windows from the real table profiles and *requests* calculations; the
calculator (engine/calc.py) runs them. Every figure shown in the sheet is inserted by code from calc_log or from a cited
fact; prose written by the LLM is checked so it cannot contain a figure that no cited source contains.

Deterministic guards applied to every card after the LLM (they hold even if the model ignores its prompt):
  1. method change: a baseline and a final that come from different values of a source/method/cohort column are refused;
  2. definition change: a card whose cited facts say the definition changed between baseline and final is "context only";
  3. target: a card's target must cite a fact about the same measure, otherwise it reads "none set";
  4. signed figure: a calculation that does not reproduce the signed source is never the headline; the signed figure is
     (or, with no signed baseline, the calculation is context) and the recalculation moves to the working notes.
Survey tables get a card built entirely by code (n, means, answer counts, repeated-comment check).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from engine import llm, methods
from engine.calc import CalcError, Calculator, render_calc_log_md
from engine.ledger import fact_text, numbers_in, read_ledger, unsupported_numbers
from engine.profile import library_profiles
from engine.runio import CITE_LEGEND, add_refusals, log_stage, write_json
from engine.schemas import CalcRequest, MetricsOutput

SKIP_VERIFIED_BY = {"exif", "vision"}
REMOVED = "[removed: contains figures not found in the cited sources]"
NONE_SET = "none set"
NOT_RESULT = ("refused", "context_only")   # card statuses whose figures may never be cited as a result

FUNCTION_CATALOGUE = [
    {"fn": "ratio_sum", "args": "file, num (column), den (column), where, scale=100, unit='%', decimals=1",
     "does": "sum(num)/sum(den)*scale over selected rows (pooled ratio, e.g. a compliance rate)"},
    {"fn": "rate_per_1000", "args": "file, num, den, where, unit, decimals=2", "does": "sum(num)/sum(den)*1000 (e.g. events per 1,000 hours)"},
    {"fn": "sum_window", "args": "file, col, where, unit, decimals", "does": "sum of a column over selected rows"},
    {"fn": "mean_window", "args": "file, col, where, weight=None, unit, decimals=1", "does": "mean of a column over selected rows (weighted if weight given)"},
    {"fn": "median_window", "args": "file, col, where, unit, decimals=1", "does": "median of a column over selected rows (a median of pre-aggregated rows)"},
    {"fn": "count_rows", "args": "file, where, unit, decimals=0", "does": "number of rows matching the filter"},
    {"fn": "duplicate_count", "args": "file, col, where", "does": "how many non-empty values of a column repeat an earlier row (data-quality check)"},
    {"fn": "pct_change", "args": "old, new, decimals=0", "does": "(new-old)/old*100; old/new are calc_ids or {value, fact_id}"},
    {"fn": "difference", "args": "a, b, unit, decimals=1", "does": "a-b; operands are calc_ids or {value, fact_id}"},
    {"fn": "mean_of", "args": "values (list of calc_ids or {value, fact_id}), unit, decimals=1", "does": "mean of cited values"},
    {"fn": "multiply", "args": "a, factor, unit, decimals=1", "does": "a x factor (e.g. annualise); operands are calc_ids or {value, fact_id}"},
    {"fn": "business_days", "args": "start (ISO date), n, holidays=[]", "does": "date n business days after start"},
]
FILTER_HELP = ('where is a dict: column -> value | list of values | {"between":[a,b]} | {"gte"|"lte"|"gt"|"lt"|"ne": v} | '
               '{"contains": text}; ISO dates compare as text. Several keys are ANDed.')
_GENERIC = {"reduction", "target", "targets", "measured", "average", "percent", "period", "during", "result", "results", "rate", "time"}


def _compact(f: dict) -> dict:
    return {"fact_id": f["fact_id"], "file": f["file"], "source_type": f["source_type"], "source_rank": f["source_rank"],
            "date": f["date"], "type": f["type"], "actor": f["actor"], "claim": f["claim"], "status": f["status"],
            "numbers": [f"{n['v']:g} {n['unit']}" for n in f["numbers"]]}


def _execute(calc: Calculator, req: CalcRequest | None, errors: list[str]) -> dict | None:
    if req is None:
        return None
    try:
        return calc.call(req.fn, req.calc_id, **json.loads(req.args_json))
    except (CalcError, json.JSONDecodeError, TypeError, KeyError, ValueError) as e:
        errors.append(f"{req.calc_id} ({req.fn}): {str(e)[:200]}")
        return None


# ------------------------------------------------------------------ guards
def _stem(w: str) -> str:
    return w[:-1] if w.endswith("s") and len(w) > 3 else w


def _tokens(s: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z]{3,}|\d+", s.lower())}


def same_kpi(kpi_id: str, title: str, fact: dict) -> bool:
    """A target fact must be about the same measure: it names the card's id, or shares two distinctive words with its title."""
    text = fact_text(fact)
    if re.search(rf"\b{re.escape(kpi_id)}\b", text):
        return True
    words = lambda s: {_stem(w) for w in re.findall(r"[a-z]{5,}", s.lower())} - _GENERIC  # noqa: E731
    return len(words(title) & words(text)) >= 2


def signed_headline(m: dict, status_facts: list[dict]) -> dict | None:
    """The signed figure for a measurement whose recalculation does not reproduce it: chosen from the labelled numbers of the
    signed fact by matching the words of the measurement's label and window (a unique best match, same unit family)."""
    unit = re.sub(r"[^a-z%]", "", (m["entry"]["unit"] or "").lower())
    want = _tokens(m["label"] + " " + m["window_text"])
    scored = []
    for f in status_facts:
        for n in f["numbers"]:
            if re.search(r"target|threshold|window|baseline", n["label"], re.I):
                continue
            nu = re.sub(r"[^a-z%]", "", n["unit"].lower())
            if unit and nu and unit[:3] != nu[:3]:
                continue
            scored.append((len(want & _tokens(n["label"])), n, f))
    if not scored:
        return None
    top = max(s[0] for s in scored)
    best = [s for s in scored if s[0] == top]
    if top < 1 or len(best) != 1:
        return None
    _, n, f = best[0]
    return {"display": f"{n['v']:g}{'' if n['unit'][:1] in ('%', '') else ' '}{n['unit']}", "value": n["v"], "unit": n["unit"], "fact_id": f["fact_id"]}


def _refs(args) -> set[str]:
    if isinstance(args, str):
        return {args} if args.startswith("C-") else set()
    if isinstance(args, dict):
        return set().union(*(_refs(v) for v in args.values())) if args else set()
    if isinstance(args, list):
        return set().union(*(_refs(v) for v in args)) if args else set()
    return set()


def bad_window_bounds(calc: Calculator, entry: dict) -> list[str]:
    """A `between` window whose start or end is not a value of its column (for example a date that is not a week start) silently
    drops or adds data; the model must pick bounds from the values the table actually has."""
    if not entry or not entry.get("file"):
        return []
    try:
        df, _ = calc._load(entry["file"])
    except CalcError:
        return []
    out = []
    for col, cond in (entry.get("filter") or {}).items():
        if isinstance(cond, dict) and "between" in cond and col in df.columns:
            have = set(df[col].astype(str))
            out += [f"window bound {b!r} is not a value of '{col}' in {entry['file']}: the window may drop or add data" for b in cond["between"] if str(b) not in have]
    return out


def method_change_of(calc: Calculator, meas: list[dict], pattern: str) -> dict | None:
    base = next((m for m in meas if m["role"] == "baseline" and m["entry"]), None)
    fin = next((m for m in meas if m["role"] == "final" and m["entry"]), None)
    if not (base and fin and base["entry"]["file"] and base["entry"]["file"] == fin["entry"]["file"]):
        return None
    try:
        df, _ = calc._load(base["entry"]["file"])
        cmp = methods.compare_windows(df, calc._select(df, base["entry"]["filter"]), calc._select(df, fin["entry"]["filter"]), pattern)
    except CalcError:
        return None
    return cmp if (cmp["differ"] or cmp["mixed"]) else None


def _method_reason(cmp: dict) -> str:
    bits = [f"column '{d['column']}': baseline = {', '.join(d['baseline_values'])}; final = {', '.join(d['final_values'])}" for d in cmp["differ"]]
    bits += [f"the {x['window']} window mixes {', '.join(x['values'])} in '{x['column']}'" for x in cmp["mixed"]]
    return ("Baseline and final come from different measurement methods or populations (" + "; ".join(bits) +
            "), so no before/after change may be claimed. Compare only figures from one method.")


CHANGE_FNS = {"difference", "pct_change"}


def plain_mean(req, definitions_say_weighted: bool, errors: list[str]):
    """A mean of a daily or weekly series is the plain mean of its values unless a cited definition says the measure is weighted.
    A weight the model added on its own is dropped (and said so), so the figure matches how the source documents average it."""
    if req is None or req.fn != "mean_window" or definitions_say_weighted:
        return req
    args = json.loads(req.args_json or "{}")
    if not args.get("weight"):
        return req
    errors.append(f"NOTE: {req.calc_id}: plain mean of the values; the weight '{args['weight']}' was dropped because no cited definition says this measure is weighted")
    args["weight"] = None
    return req.model_copy(update={"args_json": json.dumps(args)})


def build_cards(out: MetricsOutput, calc: Calculator, by_id: dict[str, dict], conflicts: dict[str, dict], *,
                method_pattern: str = methods.DEFAULT_PATTERN, skip_files: set[str] | None = None) -> tuple[list[dict], list[dict]]:
    chunk_text: dict[str, str] = {}
    for f in by_id.values():
        chunk_text[f["chunk_id"]] = chunk_text.get(f["chunk_id"], "") + " " + fact_text(f)

    def ok_ids(ids):
        return [i for i in ids if i in by_id]

    cards, refusals = [], []
    for c in out.cards:
        if skip_files and any(json.loads(r.args_json or "{}").get("file") in skip_files
                              for r in [m.calc for m in c.measurements if m.calc] + list(c.derived)):
            continue                                            # survey tables get a card built by code
        errors: list[str] = []
        d_ids, t_ids, s_ids = ok_ids(c.definition_fact_ids), ok_ids(c.target_fact_ids), ok_ids(c.status_fact_ids)
        meas = []
        weighted = any("weighted" in (by_id[i]["claim"] + " " + by_id[i]["quote"]).lower() for i in d_ids + s_ids)
        for m in c.measurements:
            entry = _execute(calc, plain_mean(m.calc, weighted, errors), errors)
            cited = m.cited_fact_id if m.cited_fact_id in by_id else None
            if m.calc is None and cited is None:
                errors.append(f"measurement '{m.label}' has neither a calculation nor a cited fact")
            if m.calc is not None and (m.cited_fact_id or m.cited_value is not None):
                errors.append(f"measurement '{m.label}' has both a calculation and a cited value: use two measurements")
            cval = None
            if cited and m.cited_value is not None:
                if abs(m.cited_value) in numbers_in(by_id[cited]["quote"] + " " + by_id[cited]["claim"]):
                    cval = {"value": m.cited_value, "unit": m.cited_unit or ""}
                    if (hi := range_end(by_id[cited]["quote"], m.cited_value)) is not None:
                        cval["range_to"] = hi                  # the source states a range: never show only one end
                else:
                    errors.append(f"cited value {m.cited_value} does not occur in {cited}")
            elif m.calc is None:
                errors.append(f"measurement '{m.label}' cites {cited} without a cited_value")
            method_text = m.method_text
            if entry and entry["fn"] == "mean_window" and not entry["args"].get("weight"):
                method_text = re.sub(r"\bweighted\s+", "", method_text, flags=re.IGNORECASE)
                method_text = method_text[:1].upper() + method_text[1:]
            meas.append({"role": m.role, "label": m.label, "window_text": m.window_text, "method_text": method_text,
                         "calc_id": m.calc.calc_id if m.calc else None, "entry": entry, "cited_fact_id": cited,
                         "cited": cval, "filter": entry["filter"] if entry else None,
                         "rows_used": entry["rows_used"] if entry else None})

        suspect = set()
        for m in meas:                                   # guard 5: window bounds must be real values of the column
            if bad := bad_window_bounds(calc, m["entry"]):
                suspect.add(m["calc_id"])
                errors += [f"{m['calc_id']}: {b}" for b in bad]
        # guard 4: a computed baseline/final must reproduce a number in the signed source the card cites for its status
        signed_nums = numbers_in(" ".join(by_id[i]["quote"] + " " + by_id[i]["claim"] for i in s_ids))
        mismatch = False
        for m in meas:
            if m["role"] in ("baseline", "final") and m["entry"] and signed_nums and m["entry"]["unit"] != "date":
                head = m["entry"]["display"].split()[0]
                dec = len(head.split(".")[1].rstrip("%")) if "." in head else 0
                if not any(abs(abs(m["entry"]["result"]) - n) <= 0.5 * 10 ** -dec + 1e-9 for n in signed_nums):
                    m["signed_mismatch"] = {"fact_id": s_ids[0], "numbers": sorted(signed_nums)}
                    mismatch = True
                    errors.append(f"{m['calc_id']}: calculated {m['entry']['display']} does not match the signed source {s_ids[0]}")
                    if h := signed_headline(m, [by_id[i] for i in s_ids]):
                        m["headline"] = h                       # the signed figure is the headline; the recalculation is a working note
                    elif m["role"] == "baseline":               # the signed source gives no baseline: the calculation is context only
                        m["role"], m["label"] = "other", "Context, not a signed baseline: " + m["label"]
        derived = [e for e in (_execute(calc, plain_mean(r, weighted, errors), errors) for r in c.derived) if e]
        bad_ids = {m["calc_id"] for m in meas if m.get("signed_mismatch") and m["calc_id"]}
        hidden = [d for d in derived if _refs(d["args"]) & bad_ids]          # a change computed from a non-signed value
        derived = [d for d in derived if d not in hidden]
        # guard 6: a change (difference or percent change) needs a real baseline: one operand must be a baseline measurement.
        # A baseline that was demoted to context (not the signed one) does not count, so no change value is shown without one.
        baseline_ids = {m["calc_id"] for m in meas if m["role"] == "baseline" and m["calc_id"]}
        baseline_cited = [m["cited"]["value"] for m in meas if m["role"] == "baseline" and m.get("cited")]   # a baseline taken from a cited fact
        based = set(baseline_ids)
        for _ in derived:        # a value built from a baseline (directly or through another derived value) is baseline-based too
            for d in derived:
                operands = d.get("inputs", {}).get("operands", [])
                if d["calc_id"] not in based and ((_refs(d["args"]) & based) or any(abs(o["value"] - v) < 1e-9 for o in operands for v in baseline_cited)):
                    based.add(d["calc_id"])
        unbased = [d for d in derived if d["fn"] in CHANGE_FNS and d["calc_id"] not in based]
        for d in unbased:
            d["why"] = "no cited baseline, so this is not shown as a change"
            errors.append(f"{d['calc_id']}: {d['why']}")
        hidden, derived = hidden + unbased, [d for d in derived if d not in unbased]

        claim_status, refusal_reason = c.claim_status, c.refusal_reason
        # guard 1: baseline and final from different methods or populations -> refused
        mc = method_change_of(calc, meas, method_pattern)
        if mc:
            claim_status, refusal_reason = "refused", _method_reason(mc)
            hidden, derived = hidden + derived, []
            refusals.append({"item": f"{c.kpi_id} method change", "reason": refusal_reason})
        # guard 2: the definition changed between baseline and final -> context, not a result
        dchg = ok_ids(c.definition_change_fact_ids) if c.definition_changed else []
        if c.definition_changed and not dchg:
            errors.append("definition_changed is set without a valid cited fact: ignored")
        if dchg and claim_status != "refused":
            claim_status = "context_only"
            hidden, derived = hidden + derived, []
            refusals.append({"item": f"{c.kpi_id} definition change", "reason": "the definition changed between baseline and final: context, not a result"})
        # guard 3: a target must cite a fact about the same measure
        target_text = c.target_text
        if target_text:
            t_ids = [i for i in t_ids if same_kpi(c.kpi_id, c.title, by_id[i])]
            if not t_ids:
                refusals.append({"item": f"{c.kpi_id} target", "reason": f"the cited target is not about this measure: set to '{NONE_SET}'", "text": target_text[:120]})
                target_text = NONE_SET

        contribs = [{"text": k.text, "fact_ids": ok_ids(k.fact_ids)} for k in c.contributors]
        contribs = [k for k in contribs if k["fact_ids"]]
        cited_ids = set(d_ids + t_ids + s_ids + dchg + [i for k in contribs for i in k["fact_ids"]]
                        + [m["cited_fact_id"] for m in meas if m["cited_fact_id"]])
        support = " ".join(chunk_text[x] for x in {by_id[i]["chunk_id"] for i in cited_ids})
        for cid in c.conflict_ids:
            if cid in conflicts:
                support += " " + " ".join(chunk_text[by_id[i]["chunk_id"]] for i in conflicts[cid]["fact_ids"] if i in by_id)
        for r in c.derived + [m.calc for m in c.measurements if m.calc]:
            support += f" {r.args_json} {r.calc_id}"
        support += " " + " ".join(f"{e['display']} {e['derivation']}" for e in (calc.log or []))

        def clean(text: str | None, what: str) -> str | None:
            if text and text != NONE_SET and (bad := unsupported_numbers(text, support)):
                refusals.append({"item": f"{c.kpi_id} {what}", "reason": f"figures not in cited sources: {bad}", "text": text[:160]})
                return REMOVED
            return text

        if claim_status == "usable" and (mismatch or hidden or suspect):
            claim_status = "usable_with_caveat"
        not_result = claim_status in NOT_RESULT
        unusable = sorted({m["calc_id"] for m in meas if m["calc_id"] and (not_result or m.get("signed_mismatch") or m["calc_id"] in suspect)}
                          | {d["calc_id"] for d in derived if not_result} | {d["calc_id"] for d in hidden})
        cards.append({
            "kpi_id": c.kpi_id, "title": c.title, "definition": clean(c.definition, "definition"), "definition_fact_ids": d_ids,
            "target_text": clean(target_text, "target"), "target_fact_ids": t_ids, "measurements": meas, "derived": derived,
            "working_notes": [{"calc_id": d["calc_id"], "display": d["display"], "derivation": d["derivation"], **({"why": d["why"]} if d.get("why") else {})} for d in hidden],
            "status": "n/a" if claim_status == "context_only" else c.status, "status_fact_ids": s_ids,
            "contributors": [k for k in ({"text": clean(k["text"], "contributor"), "fact_ids": k["fact_ids"]} for k in contribs) if k["text"] != REMOVED],
            "conflict_ids": [x for x in c.conflict_ids if x in conflicts], "claim_status": claim_status,
            "caveat": clean(c.caveat, "caveat"), "refusal_reason": clean(refusal_reason, "refusal reason"), "assumption": c.assumption,
            "definition_changed": bool(dchg), "definition_change_fact_ids": dchg, "method_change": mc, "unusable_calcs": unusable,
            "calc_errors": errors})
        if errors:
            refusals.extend({"item": f"{c.kpi_id} calculation", "reason": e} for e in errors)
    return cards, refusals


# ------------------------------------------------------------------ survey card built by code
def build_survey_cards(calc: Calculator, manifest_files: list[dict], by_id: dict[str, dict]) -> list[dict]:
    """For each survey table: n, the mean of every 1-5 rating column, a count per answer of every short-answer column, and a
    repeated-comment check. All figures come from calc.py; nothing is written by a model."""
    import pandas as pd

    cards = []
    for e in manifest_files:
        if e.get("source_type") != "survey_responses":
            continue
        f = e["file"]
        df, _ = calc._load(f)
        tag = re.sub(r"[^A-Za-z0-9]+", "-", Path(f).stem)[:24]
        meas, notes = [], []

        def add(label, req_id, fn, **args):
            entry = calc.call(fn, req_id, file=f, **args)
            meas.append({"role": "other", "label": label, "window_text": "all responses", "method_text": "computed from the survey rows",
                         "calc_id": req_id, "entry": entry, "cited_fact_id": None, "cited": None, "filter": entry["filter"],
                         "rows_used": entry["rows_used"]})
            return entry

        add("Respondents (n)", f"C-{tag}-n", "count_rows")
        dup_total = 0
        for col in df.columns:
            s = df[col]
            numeric = pd.api.types.is_numeric_dtype(s)
            if numeric and s.dropna().between(1, 5).all() and s.nunique() <= 5:
                add(f"Mean of {col} (1 = low, 5 = high)", f"C-{tag}-mean-{col}", "mean_window", col=col, decimals=2)
            elif not numeric and re.search(r"comment|note|remark|text", col, re.I):      # free text, whatever its number of distinct values
                entry = add(f"Comments that repeat an earlier row ({col})", f"C-{tag}-dup-{col}", "duplicate_count", col=col)
                dup_total += int(entry["result"])
            elif not numeric and 1 < s.nunique() <= 4 and not re.search(r"respondent|id$|role|area|name", col, re.I):
                for v in s.value_counts().index:
                    add(f"Answers '{v}' to {col}", f"C-{tag}-{col}-{v}", "count_rows", where={col: v})
        caveat = ("Self-reported ratings from a small paper survey; read them as direction, not proof."
                  + (f" {dup_total} comment(s) repeat an earlier row: treat that as a data-quality issue, quote only unique comments and "
                     "attribute them by role." if dup_total else ""))
        facts = [i for i, x in by_id.items() if x["file"] == f and x.get("verified_by") == "quote_match"][:3]
        cards.append({"kpi_id": f"SURVEY-{tag}", "title": "Survey responses", "definition": "Responses read from the survey table; every figure is computed from its rows.",
                      "definition_fact_ids": facts, "target_text": None, "target_fact_ids": [], "measurements": meas, "derived": [], "working_notes": [],
                      "status": "n/a", "status_fact_ids": [], "contributors": [], "conflict_ids": [], "claim_status": "usable_with_caveat",
                      "caveat": caveat, "refusal_reason": None, "assumption": False, "definition_changed": False, "definition_change_fact_ids": [],
                      "method_change": None, "unusable_calcs": [], "calc_errors": []})
    return cards


# ------------------------------------------------------------------ rendering
def span_text(filt: dict | None) -> str:
    """For a weekly table filtered on week-start values, the days the window really covers (the last week runs six more days)."""
    from datetime import date, timedelta
    for col, cond in (filt or {}).items():
        if "week" in col.lower() and isinstance(cond, dict) and "between" in cond:
            try:
                a, b = date.fromisoformat(str(cond["between"][0])), date.fromisoformat(str(cond["between"][1]))
            except ValueError:
                return ""
            return f" (weeks starting {a.isoformat()} to {b.isoformat()}, i.e. {a.isoformat()} to {(b + timedelta(days=6)).isoformat()})"
    return ""


_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:to|–|—|-)\s*(\d+(?:\.\d+)?)")


def range_end(quote: str, value: float) -> float | None:
    """If `value` is one end of an 'A to B' / 'A–B' range written in the quote, the other end; else None."""
    for a, b in _RANGE.findall(quote):
        a, b = float(a), float(b)
        if abs(value) in (a, b) and a < b:
            return b if abs(value) == a else a
    return None


def cited_display(cv: dict) -> str:
    """A cited value as text, with both ends when its source gives a range."""
    u = cv.get("unit") or ""
    sep = "" if not u or u[0] in "% " else " "
    if cv.get("range_to") is not None:
        lo, hi = sorted((cv["value"], cv["range_to"]))
        return f"{lo:g} to {hi:g}{sep}{u}"
    return f"{cv['value']:g}{sep}{u}"


def baseline_cell(c: dict, base: dict | None, val) -> str:
    """The baseline the change was computed from: an average of several baseline values if the change uses one, else the baseline(s)."""
    chg = next((d for d in c["derived"] if d["fn"] in CHANGE_FNS), None)
    if chg:
        for r in sorted(_refs(chg["args"])):
            d = next((x for x in c["derived"] if x["calc_id"] == r and x["fn"] not in CHANGE_FNS), None)
            if d:
                what = {"mean_of": "mean", "sum_of": "sum"}.get(d["fn"], d["fn"].replace("_", " "))
                return f"{d['display']} ({what} of the baseline values)"
    bases = [m for m in c["measurements"] if m["role"] == "baseline"]
    return " / ".join(val(m) for m in bases) if len(bases) > 1 else val(base)


def _src(f: dict) -> str:
    return f'`{f["file"]}` {f["loc"]} [{f["fact_id"]}]'


def render(cards: list[dict], by_id: dict[str, dict], conflicts: dict[str, dict], calc_log: list[dict]) -> str:
    L = ["# Results sheet", "",
         "One card per result. Every number below is produced by `engine/calc.py` (full working in `calc_log.json` and at the "
         "end of this sheet) or quoted from a cited source file. Estimates are labelled ASSUMED. Refused claims and context-only "
         "figures are listed so nobody repeats them as results. Where a recalculation could not reproduce a signed figure, the "
         "signed figure is the headline and the recalculation is in the working notes.", "", CITE_LEGEND, "",
         "| Result | Baseline | Final | Change | Target | Status | Claim status |", "|---|---|---|---|---|---|---|"]

    def val(m):
        if m is None:
            return "-"
        if m.get("headline"):
            h = m["headline"]
            return f"{h['display']} (signed figure, {h['fact_id']})"
        if m["entry"] and m.get("signed_mismatch"):
            return f"{m['entry']['display']} (calculated, not the signed figure)"
        if m["entry"]:
            return m["entry"]["display"]
        if m.get("cited"):
            return f"{cited_display(m['cited'])} (as stated in {m['cited_fact_id']})"
        return "n/a"

    for c in cards:
        base = next((m for m in c["measurements"] if m["role"] == "baseline"), None)
        fin = next((m for m in c["measurements"] if m["role"] == "final"), None)
        chg = next((d["display"] for d in c["derived"] if d["fn"] in CHANGE_FNS), "-")   # the change value, not an average
        L.append(f"| {c['kpi_id']} {c['title']} | {baseline_cell(c, base, val)} | {val(fin)} | {chg} | {c['target_text'] or '-'} | "
                 f"{c['status'].replace('_', ' ')} | {c['claim_status'].replace('_', ' ')} |")
    L.append("")
    for c in cards:
        L += [f"## {c['kpi_id']} - {c['title']}", "", f"**Claim status: {c['claim_status'].replace('_', ' ').upper()}**"
              + (" (contains ASSUMED figures)" if c["assumption"] else ""), ""]
        if c["claim_status"] == "context_only":
            L.append("- **CONTEXT, NOT A RESULT:** what is counted changed between the baseline and the final period, so the figures "
                     "below are context and no change may be claimed. " + " ".join(f"[{i}]" for i in c["definition_change_fact_ids"]))
        if c["claim_status"] == "refused":
            L.append(f"- **Refused:** {c['refusal_reason'] or ''}")
            L += [f"- Claim found in: {_src(by_id[i])}: \"{' '.join(by_id[i]['quote'].split())[:140]}\"" for i in c["definition_fact_ids"][:4]]
        else:
            L.append(f"- **Definition:** {c['definition']}  " + " ".join(f"[{i}]" for i in c["definition_fact_ids"]))
            if c["target_text"]:
                L.append(f"- **Target:** {c['target_text']}  " + " ".join(f"[{i}]" for i in c["target_fact_ids"]))
            if c["status"] != "n/a":
                L.append(f"- **Status:** {c['status'].replace('_', ' ')}  " + " ".join(f"[{i}]" for i in c["status_fact_ids"]))
        for m in c["measurements"]:
            L.append(f"- **{m['role'].capitalize()} - {m['label']}:** **{val(m)}**; window: {m['window_text']}{span_text(m['filter'])}; method: {m['method_text']}"
                     + (f"; calculation `{m['calc_id']}`" if m["calc_id"] else "")
                     + (f"; taken from {_src(by_id[m['cited_fact_id']])}" if m["cited_fact_id"] else ""))
            if m["entry"]:
                L.append(f"  - working: {m['entry']['derivation']}; filter {json.dumps(m['filter'], ensure_ascii=False)}; {m['rows_used']} rows")
            if m.get("headline") and m["entry"]:
                L.append(f"  - working note (recalculated, NOT the headline): {m['entry']['display']}; the signed definition could not be reproduced "
                         "from the weekly aggregates")
        for d in c["derived"]:
            L.append(f"- **Derived `{d['calc_id']}`:** **{d['display']}** - {d['derivation']}")
        for w in c.get("working_notes", []):
            L.append(f"- **Working note (not a result):** `{w['calc_id']}` = {w['display']} - {w['derivation']}" + (f" ({w['why']})" if w.get("why") else ""))
        if c["caveat"]:
            L.append(f"- **Caveat:** {c['caveat']}")
        if c["contributors"]:
            L.append("- **Other contributors (credit is shared):**")
            L += [f"  - {k['text']}  " + " ".join(f"[{i}]" for i in k["fact_ids"]) for k in c["contributors"]]
        for cid in c["conflict_ids"]:
            x = conflicts[cid]
            L.append(f"- **Conflicting sources ({cid}, {x['kind']}):** {x['topic']}. Used: "
                     + (f"{x['winner_detail']['file']} {x['winner_detail']['loc']} [{x['winner']}]" if x["winner_detail"] else "none")
                     + ". Not used: " + "; ".join(f"{d['file']} {d['loc']} [{d['fact_id']}]" for d in x["losers_detail"])
                     + f". Why: {x['reason']}")
        for e in c["calc_errors"]:
            L.append(f"- **Method note:** {e[6:]}" if e.startswith("NOTE: ") else f"- **Check for the reviewer:** {e}")
        L.append("")
    L += ["## Calculation log", "", render_calc_log_md(calc_log), ""]
    return "\n".join(L)


def auto_conflicts(series: list[dict], cards: list[dict]) -> list[dict]:
    """Conflicts found by code, not by a model: a method-like column that switches over time, and cards refused for mixing methods."""
    out = []
    for s in series:
        if s["kind"] == "switch":
            a, b = s["values"][0], s["values"][-1]
            out.append({"conflict_id": f"XA-{len(out) + 1:03d}", "kind": "different_method", "auto": True, "file": s["file"], "column": s["column"],
                        "topic": f"{s['file']}: '{s['column']}' switches from {', '.join(s['values'][:-1])} to {b} on {s['switch_date']}",
                        "reason": f"Figures before and after {s['switch_date']} come from different sources and are not comparable; use one source only.",
                        "values": s["values"], "switch_date": s["switch_date"]})
        else:
            out.append({"conflict_id": f"XA-{len(out) + 1:03d}", "kind": "segments", "auto": True, "file": s["file"], "column": s["column"],
                        "topic": f"{s['file']}: '{s['column']}' has overlapping groups ({', '.join(s['values'])})",
                        "reason": "Report each group separately; a blended figure hides groups that behave differently.", "values": s["values"]})
    for c in cards:
        if c.get("method_change"):
            out.append({"conflict_id": f"XA-{len(out) + 1:03d}", "kind": "different_method", "auto": True, "card": c["kpi_id"],
                        "topic": f"{c['kpi_id']}: baseline and final use different methods", "reason": c["refusal_reason"]})
    return out


def run(run_dir: Path, library: Path) -> dict:
    ledger = [f for f in read_ledger(run_dir) if f.get("verified_by") not in SKIP_VERIFIED_BY]
    by_id = {f["fact_id"]: f for f in ledger}
    cj = json.loads((run_dir / "conflicts.json").read_text(encoding="utf-8"))
    conflicts = {c["conflict_id"]: c for c in cj["conflicts"]}
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["files"]
    tables = library_profiles(library, manifest)
    series = cj.get("series_changes") or methods.detect_series_changes(library, manifest)
    survey_files = {e["file"] for e in manifest if e.get("source_type") == "survey_responses"}
    payload = {"facts": [_compact(f) for f in ledger],
               "conflicts": [{k: c[k] for k in ("conflict_id", "topic", "kind", "winner", "losers", "reason", "claim_to_refuse")}
                             for c in cj["conflicts"]],
               "method_changes": [{k: s[k] for k in ("file", "column", "kind", "values", "switch_date", "ranges")} for s in series],
               "tables": tables, "functions": FUNCTION_CATALOGUE, "filter_help": FILTER_HELP}
    out = llm.call_json("metrics", MetricsOutput, payload, run_dir)

    (run_dir / "calc_log.json").unlink(missing_ok=True)  # a metrics run starts a fresh calculation log
    calc = Calculator(library, run_dir, facts=by_id)
    cards, refusals = build_cards(out, calc, by_id, conflicts, skip_files=survey_files)
    cards += build_survey_cards(calc, manifest, by_id)
    cj["series_changes"], cj["auto_conflicts"] = series, auto_conflicts(series, cards)
    write_json(run_dir / "conflicts.json", cj)
    write_json(run_dir / "unusable_calcs.json", sorted({u for c in cards for u in c["unusable_calcs"]}))
    (run_dir / "outputs").mkdir(exist_ok=True)
    (run_dir / "outputs" / "results_sheet.md").write_text(render(cards, by_id, conflicts, calc.log), encoding="utf-8")
    (run_dir / "results_cards.json").write_text(json.dumps(cards, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    add_refusals(run_dir, "metrics", refusals)
    log_stage(run_dir, "metrics", n_cards=len(cards), n_calcs=len(calc.log), n_refusals=len(refusals),
              prompt_version=llm.prompt_version("metrics"))
    return {"cards": cards, "n_calcs": len(calc.log), "refusals": refusals}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A5 Metrics analyst: ledger + tables -> results_sheet.md + calc_log.json")
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--library", default="library", type=Path)
    args = ap.parse_args(argv)
    res = run(args.run_dir, args.library)
    print(f"{len(res['cards'])} cards, {res['n_calcs']} calculations, {len(res['refusals'])} refusals/errors")
    for c in res["cards"]:
        shown = [f"{m['role']}={m['entry']['display'] if m['entry'] else m['cited_fact_id']}" for m in c["measurements"]]
        print(f"  {c['kpi_id']:<14} {c['claim_status']:<18} {c['status']:<8} {shown[:4]}"
              + (f" ERR {c['calc_errors']}" if c["calc_errors"] else ""))
    for r in res["refusals"]:
        print("  !", r["item"], "|", r["reason"][:120])
    return 0


if __name__ == "__main__":
    sys.exit(main())
