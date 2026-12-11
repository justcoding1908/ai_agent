"""A1 Rulebook safety behaviours, with the LLM stubbed (no API calls)."""
import json

import pytest

from engine.agents import rulebook
from engine.schemas import ContractParameters, ContractRule, RulebookOutput

CONTRACT = "15.2 The Vendor may describe the Services if it:\n(b) does not disclose any location below the level of country;\n"


def _write_chunks(run_dir, chunks):
    run_dir.mkdir(parents=True)
    (run_dir / "chunks.jsonl").write_text("\n".join(json.dumps(c) for c in chunks), encoding="utf-8")


def _chunk(cid, text, st="contract_clause"):
    return {"chunk_id": cid, "file": "f.md", "loc": "lines 1-2", "text": text, "source_type": st, "kind": "text"}


def _params():
    return ContractParameters(permitted_descriptor=None, review_business_days=None, withdrawal_notice_days=None,
                              approver_roles=[], copied_roles=[], plant_level_approval_sufficient=None, evidence=[])


def _rule(clause, quote, cid="CH-0001"):
    return ContractRule(clause=clause, text="t", test="t", category="location", kind="prohibition", chunk_id=cid, quote=quote)


def test_rule_with_invented_quote_is_dropped_and_logged(tmp_path, monkeypatch):
    run_dir = tmp_path / "r1"
    _write_chunks(run_dir, [_chunk("CH-0001", CONTRACT)])
    out = RulebookOutput(rules=[
        _rule("15.2(b)", "does not disclose any location below the level of country"),
        _rule("99.9", "the vendor may publish everything"),          # not in the contract
        _rule("15.2(c)", "x", cid="CH-9999"),                         # chunk does not exist
    ], parameters=_params(), refused=[])
    monkeypatch.setattr(rulebook.llm, "call_json", lambda *a, **k: out)
    monkeypatch.setattr(rulebook.llm, "prompt_version", lambda a: "test")
    res = rulebook.run(run_dir)
    assert [r["rule_id"] for r in res["rules"]] == ["R-15.2b"]
    assert len(res["dropped_by_verifier"]) == 2
    assert (run_dir / "rules.json").exists()


def test_stops_when_library_has_no_contract(tmp_path):
    run_dir = tmp_path / "r2"
    _write_chunks(run_dir, [_chunk("CH-0001", "hello", st="email_thread")])
    with pytest.raises(rulebook.NoContractError):
        rulebook.run(run_dir)
    assert not (run_dir / "rules.json").exists()


def test_duplicate_clause_numbers_get_unique_ids():
    taken: set[str] = set()
    assert [rulebook.rule_id_for("14.1", taken) for _ in range(3)] == ["R-14.1", "R-14.1-2", "R-14.1-3"]
