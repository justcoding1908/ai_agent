"""A deterministic stand-in for the LLM, used only by tests (T7 portability and end-to-end runs).

It reads each agent's JSON input and returns schema-valid output built with simple rules, so the whole chain
(ingest -> rulebook -> facts -> reconcile -> timeline -> metrics -> exposure -> writer -> media -> approval -> verify -> gates)
can run offline on a library the engine has never seen. It contains no knowledge of any real project; it only follows the
shape of the mini fixture library (numbered clauses, a KPI table, a transcript, a CSV).
"""
from __future__ import annotations

import json
import re

from engine.schemas import (AItem, ApprovalTextOutput, CalcRequest, ChangeLogItem, ConflictItem, ContractParameters, ContractRule,
                            Contributor, ExposureItem, ExposureOutput, FactCandidate, FactNumber, FactsOutput, ImageReadOutput, ImagesOutput,
                            Measurement, MetricsOutput, ReconcileOutput, ResultCard, RulebookOutput, SpineRow, TimelineOutput, WBlock,
                            WItem, WriterOutput, WView)

MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}


def _date(text: str) -> str | None:
    if m := re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        return m.group(0)
    if m := re.search(r"\b(\d{1,2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{4})\b", text):
        return f"{m.group(3)}-{MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"
    return None


def _category(text: str) -> str:
    t = text.lower()
    for key, cat in (("below the level of country", "location"), ("name or logo", "identity_name_logo"), ("headcount", "headcount"),
                     ("business days", "review_period"), ("withdrawn", "withdrawal"), ("commercial terms", "commercial_terms"),
                     ("describe the services only", "identity_name_logo")):
        if key in t:
            return cat
    return "other"


def rulebook(payload):
    rules, params = [], {"permitted_descriptor": None, "review_business_days": None, "withdrawal_notice_days": None,
                         "approver_roles": [], "copied_roles": [], "plant_level_approval_sufficient": None, "evidence": []}
    for ch in payload["chunks"]:
        for line in ch["text"].splitlines():
            m = re.match(r"^(\d+\.\d+)\s+(.+)$", line.strip())
            if not m:
                continue
            text = m.group(2)
            kind = "prohibition" if re.search(r"\bshall not\b|\bmay not\b", text) else "permission" if "may describe" in text else "obligation"
            rules.append(ContractRule(clause=m.group(1), text=text, test="Check the draft against: " + text[:60], category=_category(text),
                                      kind=kind, chunk_id=ch["chunk_id"], quote=text))
            params["evidence"].append(ch["chunk_id"])
            if d := re.search(r'only as "([^"]+)"', text):
                params["permitted_descriptor"] = d.group(1)
            if d := re.search(r"\((\d+)\) business days", text):
                params["review_business_days"] = int(d.group(1))
            if d := re.search(r"approval sought from the (\w+) department with a copy to (\w+)", text):
                params["approver_roles"], params["copied_roles"], params["plant_level_approval_sufficient"] = [d.group(1)], [d.group(2)], False
            if "withdrawn" in text and (d := re.search(r"\((\d+)\) days", text)):
                params["withdrawal_notice_days"] = int(d.group(1))
    params["evidence"] = sorted(set(params["evidence"]))
    return RulebookOutput(rules=rules, parameters=ContractParameters(**params), refused=[])


def fact_extractor(payload):
    facts = []
    for doc in payload["documents"]:
        for ch in doc["chunks"]:
            doc_date = _date(ch["text"])
            for raw in ch["text"].splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or re.match(r"^\|[\s|:-]+\|?$", line) or line.startswith("FICTIONAL") or len(line) < 25:
                    continue
                low = line.lower()
                typ = "claim" if doc["source_type"] == "sales_material" else "decided" if "accepted" in low else "result" if "median lead time was" in low else "context"
                nums = sorted({float(n) for n in re.findall(r"\d+(?:\.\d+)?", line)})
                facts.append(FactCandidate(chunk_id=ch["chunk_id"], claim=re.sub(r"\s*\|\s*", " ", line).strip(" -"), quote=line, type=typ,
                                           date=_date(line) or doc_date, actor=None, entities=[],
                                           numbers=[FactNumber(v=n, unit="", label="figure") for n in nums], assumption=False))
    return FactsOutput(facts=facts, refused=[])


def reconciler(payload):
    facts = payload["facts"]
    winner = next((f["fact_id"] for f in facts if f["source_type"] == "requirements_doc" and "Release lead time" in f["claim"]), None)
    out = []
    for f in facts:
        if f["source_type"] == "sales_material" and "9 days" in f["claim"] and winner:
            out.append(ConflictItem(topic="Release time claim", kind="different_method", fact_ids=[winner, f["fact_id"]], winner=winner,
                                    losers=[f["fact_id"]], claim_to_refuse=True,
                                    reason="The signed requirements define lead time as the median hours from merge to production; the sales figure uses a different measure."))
    return ReconcileOutput(conflicts=out, refused=[])


def timeline(payload):
    per_file: dict[str, int] = {}
    rows = []
    for f in payload["facts"]:
        if f["date"] and f["source_type"] != "sales_material" and per_file.get(f["file"], 0) < 3:   # a few rows from every document
            per_file[f["file"]] = per_file.get(f["file"], 0) + 1
            rows.append(SpineRow(date=f["date"], event=f["claim"], type="decided", who_decided=None, why=None, fact_ids=[f["fact_id"]],
                                 superseded_by_fact=None))
    return TimelineOutput(rows=rows, refused=[])


def metrics(payload):
    facts, conflicts = payload["facts"], payload["conflicts"]
    file, prof = next((f, p) for f, p in payload["tables"].items() if "week_start" in p["columns"])
    weeks = prof["columns"]["week_start"]["values"]
    k1 = next(f["fact_id"] for f in facts if f["source_type"] == "requirements_doc" and "Release lead time" in f["claim"])
    met = next(f["fact_id"] for f in facts if f["source_type"] == "acceptance_certificate" and "Met" in f["claim"])
    freeze = next(f["fact_id"] for f in facts if "change freeze" in f["claim"])

    def calc(cid, lo, hi):
        args = {"file": file, "col": "median_lead_hours", "where": {"week_start": {"between": [lo, hi]}}, "unit": " hours", "decimals": 0}
        return CalcRequest(fn="mean_window", calc_id=cid, args_json=json.dumps(args))

    def m(role, label, req):
        return Measurement(role=role, label=label, window_text="see the filter", method_text="mean of the weekly medians in the export", calc=req,
                           cited_fact_id=None, cited_value=None, cited_unit=None)

    card = ResultCard(kpi_id="K1", title="Release lead time", definition=next(f["claim"] for f in facts if f["fact_id"] == k1),
                      definition_fact_ids=[k1], target_text="<= 48 hours", target_fact_ids=[k1],
                      measurements=[m("baseline", "first two pilot weeks", calc("C-K1-base", weeks[0], weeks[1])),
                                    m("final", "last four pilot weeks", calc("C-K1-final", weeks[-4], weeks[-1]))],
                      derived=[CalcRequest(fn="difference", calc_id="C-K1-chg", args_json=json.dumps({"a": "C-K1-final", "b": "C-K1-base", "unit": " hours", "decimals": 0}))],
                      status="met", status_fact_ids=[met], contributors=[Contributor(text="Removal of the change freeze and new test runners also contributed", fact_ids=[freeze])],
                      conflict_ids=[c["conflict_id"] for c in conflicts][:1], claim_status="usable", caveat=None, refusal_reason=None, assumption=False,
                      definition_changed=False, definition_change_fact_ids=[])
    cards = [card]
    for c in conflicts:
        if c["claim_to_refuse"]:
            loser = c["losers"][0]
            cards.append(ResultCard(kpi_id="REF-1", title="Refused claim: release time", definition=next(f["claim"] for f in facts if f["fact_id"] == loser),
                                    definition_fact_ids=[loser], target_text=None, target_fact_ids=[], measurements=[], derived=[], status="n/a",
                                    status_fact_ids=[], contributors=[], conflict_ids=[c["conflict_id"]], claim_status="refused", caveat=None,
                                    refusal_reason="It uses a different measure from the signed definition.", assumption=False,
                                    definition_changed=False, definition_change_fact_ids=[]))
    return MetricsOutput(cards=cards, refused=[])


def exposure(payload):
    facts, rules = payload["facts"], payload["rules"]
    name_rules = [r["rule_id"] for r in rules if r["category"] == "identity_name_logo"]

    def ids(s):
        return [f["fact_id"] for f in facts if s in f["claim"]][:6]

    items = [ExposureItem(item="client company name", exact_strings=["Northwind Freight Ltd", "Northwind"], fact_ids=ids("Northwind"), risk_type="direct",
                          combined_with=[], rule_ids=name_rules, safe_replacement=payload["parameters"]["permitted_descriptor"], action="replace",
                          reason="names the client"),
             ExposureItem(item="client staff names", exact_strings=["Dana Reyes", "Priya Nair", "Sam Ortiz"], fact_ids=ids("Dana Reyes") + ids("Priya Nair"),
                          risk_type="direct", combined_with=[], rule_ids=name_rules, safe_replacement="a named person", action="replace", reason="names people")]
    return ExposureOutput(items=items, refused=[])


def writer(payload):
    res = payload["results"][0]
    calcs = {c["calc_id"]: c["display"] for c in payload["calcs"]}
    facts = payload["facts"]
    fid = lambda s: next(f["fact_id"] for f in facts if s in f["claim"])  # noqa: E731
    sent = WItem(label=None, text=f"Median release lead time fell from {calcs['C-K1-base']} to {calcs['C-K1-final']}.", cites=["C-K1-base", "C-K1-final"],
                 quote=None, assumption=False)
    target = WItem(label=None, text="The signed target was 48 hours.", cites=res["target_fact_ids"], quote=None, assumption=False)
    contrib = WItem(label=None, text=res["contributors"][0]["text"] + ".", cites=res["contributors"][0]["fact_ids"], quote=None, assumption=False)
    quote = WItem(label=None, text="The platform lead credited the team's own work.", cites=[fid("Part of the gain")], assumption=False,
                  quote="Part of the gain is our own removal of the change freeze and the new test runners we bought.")
    rule = fid("describe the services only")
    rows = [WItem(label="Naming rule", text=f"The vendor may describe the services only as {payload['descriptor']}.", cites=[rule], quote=None, assumption=False),
            WItem(label="Review", text="Descriptions are shared with the client for review before first use.", cites=[fid("shared for review")], quote=None, assumption=False)]

    def view(title, q, f, blocks):
        return WView(title=title, silent_question=q, fear_answered=f, blocks=blocks)

    return WriterOutput(
        gatekeeper=view("Fact sheet for the gatekeeper", "Is the vendor safe?", "A data leak", [WBlock(heading="What was agreed", kind="table", items=rows)]),
        user=view("A release, from the engineer's side", "Will this add work?", "Extra work", [WBlock(heading="What changed", kind="paragraphs", items=[sent, quote, contrib])]),
        buyer=view("The result for the business head", "Is it worth it?", "A failed project", [WBlock(heading="Headline", kind="paragraphs", items=[sent, target])]),
        champion=view("A note to forward", "Can I forward this?", "An overclaim", [WBlock(heading="Forwardable note", kind="paragraphs", items=[sent, contrib])]),
        refused=[])


def approval(payload):
    facts = payload["facts"]
    fid = lambda s: next(f["fact_id"] for f in facts if s in f["claim"])  # noqa: E731
    a = lambda text, *c: AItem(text=text, cites=list(c))  # noqa: E731
    rev, name, desc, wd = fid("shared for review"), fid("name or logo"), fid("describe the services only"), fid("withdrawn by written notice")
    refused = payload["refused_facts"][0]
    return ApprovalTextOutput(
        subject="Request to publish an anonymised case study", recipients=[a("To: the Marketing department", rev), a("Cc: Counsel", rev)],
        opening=[a("Thank you for the pilot that was accepted.", fid("the pilot is accepted"))],
        benefits=[a("The description follows your agreement and credits your own team's work first.", desc)],
        ask=[a("We ask you to choose one option below.", rev)],
        options=[a("[ ] A. Anonymised, described only as a European logistics company (default).", desc), a("[ ] B. Named, which needs prior written approval.", name),
                 a("[ ] C. Internal sales use only, nothing public.", name)],
        withdrawal=[a("You may withdraw by written notice; new use then stops within 14 days.", wd)],
        change_log=[ChangeLogItem(changed="We removed the claim that release time fell from 9 days to 1 day", why="It used a different measure from the signed definition.",
                                  cites=[refused["fact_id"]])], refused=[])


def image_reader(payload):
    return ImagesOutput(images=[ImageReadOutput(file=i["file"], summary="a drawn chart", elements=[]) for i in payload["images"]])


AGENTS = {"rulebook": rulebook, "fact_extractor": fact_extractor, "reconciler": reconciler, "timeline": timeline, "metrics": metrics,
          "exposure": exposure, "writer": writer, "approval": approval, "image_reader": image_reader}


def fake_call_json(agent, schema, payload, run_dir, **kwargs):
    out = AGENTS[agent](payload)
    assert isinstance(out, schema), f"{agent}: fake returned {type(out).__name__}, expected {schema.__name__}"
    return out
