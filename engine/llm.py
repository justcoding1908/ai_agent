"""One thin wrapper used by every LLM agent: Gemini first, Groq as a fallback for small requests.

- The agent's prompt is prompts/<agent>.md (versioned by content hash). Output is JSON validated by a Pydantic schema,
  with one repair retry on invalid JSON.
- Every call is cached in runs/<run_id>/llm_cache/ (reproducible, free-tier friendly) and logged to llm_log.jsonl with the model
  that actually served it, prompt version, input hash and token counts (NF8). API keys are never logged.
- Routes are tried in quality order: the primary Gemini model on EVERY key (keys from separate projects have separate daily
  quotas), then the next Gemini model on every key, then Groq (only when the request fits its small per-minute token limit and
  has no image), then the lightweight Gemini models. A route that hit its daily quota is remembered for the rest of the process,
  so later calls do not waste a request on it; a route that is only overloaded is rested for a short time.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = ROOT / "prompts"
T = TypeVar("T", bound=BaseModel)
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
REST_SECONDS = 90          # how long an overloaded route is skipped
MAX_WAIT_SECONDS = 900     # how long one call may wait for any route to come back


class LLMError(RuntimeError):
    pass


class _Daily(Exception):
    """The route's daily quota is used up."""


class _Transient(Exception):
    """Overloaded, per-minute limit, or a network drop: try again later or elsewhere."""

    def __init__(self, msg: str = "", wait: float = 0):
        super().__init__(msg)
        self.wait = wait


class _TooBig(Exception):
    """This request does not fit this route (Groq's token limit)."""


_BLOCKED_UNTIL: dict[tuple, float] = {}   # route -> time.time() until which it is skipped (inf = dead for this process)
_STRIKES: dict[tuple, int] = {}


def load_config() -> dict:
    return yaml.safe_load((ROOT / "config" / "project.yaml").read_text(encoding="utf-8"))


def prompt_version(agent: str) -> str:
    return hashlib.sha256((PROMPTS_DIR / f"{agent}.md").read_bytes()).hexdigest()[:10]


def _gemini_clients() -> list[tuple]:
    """One client per Gemini key in .env (GEMINI_API_KEY, GEMINI_API_KEY_2, ...). Keys are never logged."""
    from google import genai
    from google.genai import types

    load_dotenv(ROOT / ".env")
    names = ["GEMINI_API_KEY"] + [f"GEMINI_API_KEY_{n}" for n in range(2, 10)]
    keys = [os.getenv(n) for n in names if os.getenv(n)]
    return [(genai.Client(api_key=k, http_options=types.HttpOptions(timeout=600_000)), k) for k in keys]  # long outputs take minutes


def build_chain(primary: str, fallbacks: list[str], last_resort: list[str], n_keys: int, groq_model: str | None) -> list[tuple]:
    """Routes in quality order: (provider, model, key slot)."""
    chain = [("gemini", m, slot) for m in [primary, *fallbacks] for slot in range(n_keys)]
    if groq_model:
        chain.append(("groq", groq_model, 0))
    return chain + [("gemini", m, slot) for m in last_resort for slot in range(n_keys)]


def _call_gemini(client, model, system, parts, schema, temperature):
    from google.genai import errors, types

    config = types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json", response_schema=schema,
                                         temperature=temperature)
    try:
        resp = client.models.generate_content(model=model, contents=parts, config=config)
    except errors.APIError as e:
        msg = str(e.message or "")
        if e.code == 429 and ("perday" in msg.lower().replace(" ", "") or "per day" in msg.lower()):
            raise _Daily() from e
        if e.code in (429, 500, 503):
            raise _Transient(f"{e.code}") from e
        raise LLMError(f"API error {e.code}: {msg[:200]}") from e
    except Exception as e:  # network drop / timeout while waiting for a long answer
        raise _Transient(type(e).__name__) from e
    usage = resp.usage_metadata
    return resp.text, {"prompt_tokens": getattr(usage, "prompt_token_count", None), "output_tokens": getattr(usage, "candidates_token_count", None)}


def _call_groq(key, model, system, user, schema_json, temperature, max_output):
    """Groq's OpenAI-compatible endpoint over plain HTTP (no extra SDK). JSON mode + the schema in the prompt; we validate."""
    body = {"model": model, "temperature": temperature, "max_tokens": max_output, "reasoning_effort": "low",
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system + "\n\nReturn ONLY one JSON object that matches this JSON Schema:\n" + schema_json},
                         {"role": "user", "content": user}]}
    req = urllib.request.Request(GROQ_URL, data=json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "case-engine/0.1"})
    try:
        d = json.load(urllib.request.urlopen(req, timeout=180))
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")[:400].replace(key, "<key>")
        if e.code == 413 or "too large" in text.lower():
            raise _TooBig(text) from e
        if e.code == 429:
            if "per day" in text.lower() or "tokens per day" in text.lower():
                raise _Daily() from e
            raise _Transient("429", wait=min(float(e.headers.get("retry-after") or 20), 45)) from e
        if e.code in (500, 502, 503):
            raise _Transient(str(e.code)) from e
        raise LLMError(f"Groq error {e.code}: {text[:160]}") from e
    except Exception as e:
        raise _Transient(type(e).__name__) from e
    u = d.get("usage", {})
    return d["choices"][0]["message"]["content"], {"prompt_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}


def call_json(agent: str, schema: type[T], payload: dict, run_dir: Path, *, temperature: float = 0.0,
              max_attempts: int = 5, images: list[Path] | None = None) -> T:
    """Run one agent: prompts/<agent>.md + payload (+ optional images) -> validated `schema` instance."""
    from google.genai import types

    cfg = load_config()["llm"]
    model = cfg["model"]  # the configured model keys the cache; the model that actually served is logged
    system = (PROMPTS_DIR / f"{agent}.md").read_text(encoding="utf-8")
    contents = json.dumps({"INPUT": payload}, ensure_ascii=False)
    image_bytes = [(p.read_bytes(), "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else f"image/{p.suffix.lower().lstrip('.')}")
                   for p in (images or [])]
    image_hashes = [hashlib.sha256(b).hexdigest() for b, _ in image_bytes]
    schema_json = json.dumps(schema.model_json_schema(), sort_keys=True)
    input_hash = hashlib.sha256(json.dumps([model, system, contents, schema.model_json_schema(), image_hashes], sort_keys=True).encode()).hexdigest()
    cache_file = run_dir / "llm_cache" / f"{agent}_{input_hash[:16]}.json"

    def log(served: str, extra: dict) -> None:
        run_dir.mkdir(parents=True, exist_ok=True)
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "agent": agent, "model": served,
               "prompt_version": prompt_version(agent), "input_hash": input_hash[:16], **extra}
        with (run_dir / "llm_log.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    if cache_file.exists():
        log(model, {"cached": True})
        return schema.model_validate_json(cache_file.read_text(encoding="utf-8"))

    clients = _gemini_clients()
    gkey = os.getenv("GROQ_API_KEY")
    groq_cfg = cfg.get("groq") or {}
    est_tokens = (len(system) + len(contents) + len(schema_json)) / 3.2 + groq_cfg.get("max_output_tokens", 3500)
    groq_ok = bool(gkey and groq_cfg and not image_bytes and est_tokens <= groq_cfg.get("max_input_tokens", 4500) + groq_cfg.get("max_output_tokens", 3500))
    chain = build_chain(model, cfg.get("fallback_models", []), cfg.get("last_resort_models", []), len(clients), groq_cfg.get("model") if groq_ok else None)
    secrets = [k for _, k in clients] + ([gkey] if gkey else [])

    def scrub(text: str) -> str:
        for k in secrets:
            text = text.replace(k, "<key>")
        return text

    repair, skip, deadline, calls = "", set(), time.time() + MAX_WAIT_SECONDS, 0
    while True:
        now = time.time()
        usable = [c for c in chain if c not in skip and _BLOCKED_UNTIL.get(c, 0) <= now]
        if not usable:
            soonest = min((_BLOCKED_UNTIL.get(c, 0) for c in chain if c not in skip), default=float("inf"))
            if soonest == float("inf") or soonest > deadline:
                raise LLMError(f"{agent}: daily quota used up or every route unavailable (Gemini keys: {len(clients)}, Groq: {groq_ok})")
            time.sleep(max(1.0, soonest - now))
            continue
        route = usable[0]
        provider, served, slot = route
        calls += 1
        try:
            if provider == "gemini":
                parts = [types.Part.from_bytes(data=b, mime_type=m) for b, m in image_bytes] + [contents + repair]
                text, usage = _call_gemini(clients[slot][0], served, system, parts, schema, temperature)
            else:
                text, usage = _call_groq(gkey, served, system, contents + repair, schema_json, temperature, groq_cfg.get("max_output_tokens", 3500))
            result = schema.model_validate_json(text)
        except ValidationError as e:  # the model returned JSON that breaks the schema: ask once more with the error
            if repair:
                raise LLMError(f"{agent}: output failed schema validation twice") from e
            repair = f"\n\nYour previous output failed validation: {str(e)[:500]}. Return corrected JSON only."
            continue
        except _Daily:
            _BLOCKED_UNTIL[route] = float("inf")
            continue
        except _TooBig:
            skip.add(route)
            continue
        except _Transient as e:
            _STRIKES[route] = _STRIKES.get(route, 0) + 1
            if _STRIKES[route] >= 2:                                   # rest the route; try the next one
                _BLOCKED_UNTIL[route], _STRIKES[route] = time.time() + REST_SECONDS, 0
            elif e.wait:
                time.sleep(e.wait)
            if calls > 60:
                raise LLMError(f"{agent}: gave up after {calls} calls: {scrub(str(e))[:120]}") from e
            continue
        except LLMError as e:
            raise LLMError(f"{agent}: {scrub(str(e))}") from e
        _STRIKES[route] = 0
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        log(served if provider == "gemini" else f"groq:{served}",
            {"cached": False, "attempts": calls, "fallback": route != chain[0], "key_slot": slot + 1 if provider == "gemini" else "groq", **usage})
        return result
