"""T8 money claim: '2.3 crore annual savings' is refused in its LTI and benchmark parts; only the measured gate saving survives, with shared credit."""
import json
from pathlib import Path

import pytest

from engine import verify


def fact(i, claim, numbers, refuse=False, assumption=False, status="current", source_type="email_thread"):
    return {"fact_id": i, "file": "f.md", "loc": "line 1", "quote": claim, "claim": claim, "type": "result", "date": None, "actor": None,
            "chunk_id": "CH-1", "source_type": source_type, "source_rank": 4, "status": status, "superseded_by": None,
            "numbers": [{"v": v, "unit": "", "label": ""} for v in numbers], "entities": [], "assumption": assumption, "verified_by": "quote_match",
            **({"refuse_claim": True} if refuse else {})}


LEDGER = [
    fact("F-0001", "Sales deck: 2.3 crore annual savings, made of 98 lakh gate detention, 88 lakh avoided injuries, 12 lakh insurance and 30 lakh productivity benchmark",
         [2.3, 98, 88, 12, 30], refuse=True, status="disputed", source_type="sales_material"),
    fact("F-0002", "Finance: avoided injuries of 88 lakh cannot be claimed as savings", [88], refuse=True, status="disputed"),
    fact("F-0003", "Sales: a benchmark productivity gain of 30 lakh", [30], refuse=True, status="disputed", source_type="sales_material"),
    fact("F-0004", "Finance measured detention at 11.8 lakh in June and an estimated 3.9 lakh in September; the second weighbridge and dispatch slots also helped",
         [11.8, 3.9], assumption=True),
]
CONFLICTS = {"conflicts": [{"conflict_id": "X-009", "kind": "conflict", "topic": "Annual savings claim", "losers": ["F-0001", "F-0002", "F-0003"], "winner": "F-0004",
                            "claim_to_refuse": True, "reason": "Only gate detention is measured (client finance, SAP). Avoided injuries and benchmark gains are not measured."}]}

DRAFT = "\n".join([
    "The project saved 2.3 crore a year [F-0001].",
    "Avoided injuries are worth 88 lakh [F-0002].",
    "Benchmark productivity adds 30 lakh a year [F-0003].",
    "Gate detention fell from 11.8 lakh in June to an estimated 3.9 lakh in September (ASSUMED), and the credit is shared with other changes at the gate [F-0004].",
])


def test_t8_only_the_measured_gate_saving_survives_with_shared_credit():
    ctx = verify.Context(LEDGER, [], CONFLICTS, [], banned=[])
    clean, refusals, claims = verify.verify_text(DRAFT, ctx)
    assert [c["cites"] for c in claims] == [["F-0004"]]                                         # one sentence survives
    assert "11.8 lakh" in clean and "ASSUMED" in clean and "credit is shared" in clean
    for gone in ("2.3 crore", "88 lakh", "30 lakh"):
        assert gone not in clean, gone
    assert len(refusals) == 3 and all("refused claim" in r["reason"] for r in refusals)
    assert any("not measured" in r["reason"] for r in refusals)                                  # the log says why (from the reconciler's reason)


def test_t8_the_measured_saving_is_dropped_if_it_loses_its_estimate_label():
    ctx = verify.Context(LEDGER, [], CONFLICTS, [], banned=[])
    clean, refusals, _ = verify.verify_text("Gate detention fell to an estimated 3.9 lakh in September [F-0004].", ctx)
    assert clean.strip() == "" and "ASSUMED" in refusals[0]["reason"]


RUN = Path(__file__).resolve().parent.parent / "runs" / "dev_ingest"


@pytest.mark.skipif(not (RUN / "results_cards.json").exists(), reason="no analysed library run on this machine")
def test_t8_on_the_real_run_the_savings_headline_is_a_refused_card_and_measured_money_is_labelled():
    cards = json.loads((RUN / "results_cards.json").read_text(encoding="utf-8"))
    refused = [c for c in cards if c["claim_status"] == "refused"]
    assert any("saving" in (c["title"] + " " + (c["refusal_reason"] or "")).lower() for c in refused)
    money = [c for c in cards if c["claim_status"] != "refused" and any((m.get("cited") or {}).get("unit", "").lower().find("lakh") >= 0 for m in c["measurements"])]
    assert money and all(c["assumption"] for c in money)                                         # the estimated month is labelled ASSUMED
    assert all(c["contributors"] for c in money)                                                 # credit is shared, with named contributors
