"""LLM route order: best model on every key first, then Groq for small requests, then the lightweight models.
Backends are stubbed: no network, no keys used."""
import json

import pytest
from pydantic import BaseModel

from engine import llm

CFG = llm.load_config()["llm"]
PRIMARY, FALLBACK = CFG["model"], CFG["fallback_models"][0]
LITE = CFG["last_resort_models"][0]


class Out(BaseModel):
    x: int


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    llm._BLOCKED_UNTIL.clear()
    llm._STRIKES.clear()
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setenv("GROQ_API_KEY", "groq-test-key")
    monkeypatch.setattr(llm, "_gemini_clients", lambda: [("client-1", "k1"), ("client-2", "k2")])
    yield
    llm._BLOCKED_UNTIL.clear()
    llm._STRIKES.clear()


def run(tmp_path, payload=None, images=None):
    return llm.call_json("rulebook", Out, payload or {"a": 1}, tmp_path, images=images)


def served(tmp_path):
    return [json.loads(l) for l in (tmp_path / "llm_log.jsonl").read_text(encoding="utf-8").splitlines()]


def test_chain_order_is_primary_on_every_key_then_next_best_then_groq_then_lightweight():
    chain = llm.build_chain("p", ["f"], ["l"], 2, "g")
    assert chain == [("gemini", "p", 0), ("gemini", "p", 1), ("gemini", "f", 0), ("gemini", "f", 1), ("groq", "g", 0),
                     ("gemini", "l", 0), ("gemini", "l", 1)]
    assert ("groq", "g", 0) not in llm.build_chain("p", [], [], 1, None)


def test_the_primary_model_is_tried_on_every_key_before_any_other_model(tmp_path, monkeypatch):
    calls = []

    def gem(client, model, system, parts, schema, temperature):
        calls.append((client, model))
        if client == "client-1":
            raise llm._Daily()                                   # key 1 is out of quota on the primary
        return '{"x": 1}', {"prompt_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(llm, "_call_gemini", gem)
    assert run(tmp_path).x == 1
    assert calls == [("client-1", PRIMARY), ("client-2", PRIMARY)]      # not "client-1 with the lightweight model"
    rec = served(tmp_path)[-1]
    assert rec["model"] == PRIMARY and rec["key_slot"] == 2


def test_a_route_that_hit_its_daily_quota_is_not_retried_by_later_calls(tmp_path, monkeypatch):
    calls = []

    def gem(client, model, system, parts, schema, temperature):
        calls.append((client, model))
        if client == "client-1":
            raise llm._Daily()
        return '{"x": 2}', {}

    monkeypatch.setattr(llm, "_call_gemini", gem)
    run(tmp_path, {"a": 1})
    calls.clear()
    run(tmp_path, {"a": 2})                                              # a different request (not cached)
    assert calls == [("client-2", PRIMARY)]


def test_groq_serves_a_small_request_when_the_strong_gemini_routes_are_gone(tmp_path, monkeypatch):
    def gem(client, model, system, parts, schema, temperature):
        if model in (PRIMARY, FALLBACK):
            raise llm._Daily()
        raise AssertionError("the lightweight model must not be reached while Groq can serve")

    seen = {}

    def groq(key, model, system, user, schema_json, temperature, max_output):
        seen.update(model=model, has_schema='"x"' in schema_json)
        return '{"x": 5}', {"prompt_tokens": 10, "output_tokens": 3}

    monkeypatch.setattr(llm, "_call_gemini", gem)
    monkeypatch.setattr(llm, "_call_groq", groq)
    assert run(tmp_path).x == 5
    rec = served(tmp_path)[-1]
    assert rec["model"].startswith("groq:") and rec["key_slot"] == "groq" and seen["has_schema"]


def test_a_large_request_skips_groq_and_uses_the_lightweight_gemini_model(tmp_path, monkeypatch):
    used = []

    def gem(client, model, system, parts, schema, temperature):
        used.append(model)
        if model in (PRIMARY, FALLBACK):
            raise llm._Daily()
        return '{"x": 7}', {}

    monkeypatch.setattr(llm, "_call_gemini", gem)
    monkeypatch.setattr(llm, "_call_groq", lambda *a, **k: (_ for _ in ()).throw(AssertionError("too large for Groq")))
    assert run(tmp_path, {"blob": "word " * 20000}).x == 7                # ~25k tokens: far above Groq's limit
    assert used[-1] == LITE


def test_an_image_request_never_goes_to_groq(tmp_path, monkeypatch):
    img = tmp_path / "p.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(llm, "_call_gemini", lambda c, m, s, p, sc, t: (_ for _ in ()).throw(llm._Daily()) if m in (PRIMARY, FALLBACK) else ('{"x": 3}', {}))
    monkeypatch.setattr(llm, "_call_groq", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no images on Groq")))
    assert run(tmp_path, images=[img]).x == 3


def test_groq_rejecting_a_request_as_too_large_falls_through_to_the_lightweight_model(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "_call_gemini", lambda c, m, s, p, sc, t: (_ for _ in ()).throw(llm._Daily()) if m in (PRIMARY, FALLBACK) else ('{"x": 4}', {}))
    monkeypatch.setattr(llm, "_call_groq", lambda *a, **k: (_ for _ in ()).throw(llm._TooBig("413")))
    assert run(tmp_path).x == 4


def test_overloaded_route_is_rested_and_the_next_one_serves(tmp_path, monkeypatch):
    calls = []

    def gem(client, model, system, parts, schema, temperature):
        calls.append((client, model))
        if model == PRIMARY:
            raise llm._Transient("503")
        return '{"x": 8}', {}

    monkeypatch.setattr(llm, "_call_gemini", gem)
    assert run(tmp_path).x == 8
    assert calls.count(("client-1", PRIMARY)) == 2 and calls[-1][1] == FALLBACK     # two strikes, then the next route


def test_invalid_json_gets_exactly_one_repair_then_fails(tmp_path, monkeypatch):
    n = {"calls": 0}

    def gem(client, model, system, parts, schema, temperature):
        n["calls"] += 1
        return '{"x": "not a number"}', {}

    monkeypatch.setattr(llm, "_call_gemini", gem)
    with pytest.raises(llm.LLMError, match="twice"):
        run(tmp_path)
    assert n["calls"] == 2


def test_everything_exhausted_raises_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "_call_gemini", lambda *a, **k: (_ for _ in ()).throw(llm._Daily()))
    monkeypatch.setattr(llm, "_call_groq", lambda *a, **k: (_ for _ in ()).throw(llm._Daily()))
    with pytest.raises(llm.LLMError, match="quota used up"):
        run(tmp_path)
