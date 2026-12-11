"""Apply redaction_map.json to text before an LLM writer sees it, and filter out facts that must never be used.

The writer therefore sees "the permitted descriptor" where the library says the client's name, and cannot leak what it
never read. The verifier still checks the finished text against the same list, so a leak is caught either way.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
OMITTED = "[omitted]"


def load_writer_config() -> dict:
    return yaml.safe_load((ROOT / "config" / "writer.yaml").read_text(encoding="utf-8"))


def build_replacements(redaction_map: dict, *, stage: str = "input") -> list[tuple[re.Pattern, str]]:
    """Longest string first, so 'Acme Works Limited' is replaced before 'Acme'.

    stage "input"  : what the writer is shown (names -> "[person]", dropped details -> "[omitted]"); items marked redact_input false
                     (found after the writer's input was fixed) are skipped.
    stage "output" : applied to the finished draft before verification: only replace/generalise items, with their safe wording, so a
                     sentence is rewritten rather than deleted. Dropped details stay in the text and the verifier removes the sentence."""
    forbidden = set(redaction_map.get("forbidden_strings", []))
    pairs: dict[str, str] = {}
    for it in redaction_map.get("items", []):
        if stage == "input" and it.get("redact_input", True) is False:
            continue
        people = bool(re.search(r"personnel|staff|people|person|employee", it["item"], re.IGNORECASE))
        usable = it["action"] in ("replace", "generalise") and it["safe_replacement"]
        for s in it["exact_strings"]:
            if s not in forbidden or len(s.strip()) <= 1:
                continue
            if stage == "output":
                if usable:
                    pairs[s] = it["safe_replacement"]
            elif people:   # keep the role next to the name ("[person] (AGM Finance)") so a quote is never given to the wrong role
                pairs[s] = "[person]"
            else:
                pairs[s] = it["safe_replacement"] if usable else OMITTED
    return [(re.compile(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])", re.IGNORECASE), r)
            for s, r in sorted(pairs.items(), key=lambda kv: -len(kv[0]))]


def redact(text: str, repl: list[tuple[re.Pattern, str]]) -> str:
    for rx, r in repl:
        text = rx.sub(lambda _m, r=r: r, text)
    return text


def is_excluded(fact: dict, cfg: dict, *, writer: bool = False) -> bool:
    """Facts that must never be used: said privately, a request not to use a line, unapproved items (writer: also withdrawn ones)."""
    blob = f"{fact['claim']} {fact['quote']}"
    patterns = cfg.get("exclude_fact_patterns", []) + (cfg.get("writer_only_exclude_patterns", []) if writer else [])
    return any(re.search(p, blob, re.IGNORECASE) for p in patterns)
