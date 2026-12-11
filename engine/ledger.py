"""The fact ledger (ledger.jsonl): the single source of truth every output cites by fact_id.

Helpers here are deterministic checks applied to LLM-proposed facts: the quote must occur in the chunk, every number must
occur in the quote, and each fact gets the exact file line it came from.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_ID_TOKEN = re.compile(r"\b[A-Z]{1,6}(?:-[A-Za-z0-9]+)*-?\d+[A-Za-z0-9-]*\b|\b[A-Z]{1,6}-[A-Z][A-Za-z0-9-]*\b")
_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split())}


def norm(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[*_`]", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def load_ranks() -> dict:
    return yaml.safe_load((ROOT / "config" / "source_rank.yaml").read_text(encoding="utf-8"))


def source_rank(source_type: str, ranks: dict | None = None) -> int:
    ranks = ranks or load_ranks()
    return ranks["rank"].get(source_type, ranks["default_rank"])


def numbers_in(text: str, words: bool = True) -> set[float]:
    """Numbers written in `text`: digits, and (unless words=False) spelled-out zero..twenty."""
    out = set()
    for tok in _NUM.findall(text):
        try:
            out.add(float(tok.replace(",", "")))
        except ValueError:
            pass
    for w in re.findall(r"[a-z]+", text.lower()) if words else []:
        if w in _WORDS:
            out.add(float(_WORDS[w]))
    return out


def verify_numbers(quote: str, numbers: list[dict]) -> tuple[list[dict], list[dict]]:
    """Keep only numbers that literally occur in the quote (sign ignored: '-46%' may be written with a dash or minus)."""
    present = numbers_in(quote)
    kept, dropped = [], []
    for n in numbers:
        (kept if abs(n["v"]) in present else dropped).append(n)
    return kept, dropped


def file_line_of(chunk: dict, quote: str) -> int | None:
    """1-based line in the original file where the quote starts, or None if the quote is not in the chunk."""
    q = norm(quote)
    if not q or q not in norm(chunk["text"]):
        return None
    head = q[:40]
    lines = chunk["text"].split("\n")
    for i, line in enumerate(lines):
        if head in norm(line):
            if chunk["kind"] == "table":  # text line 0 is the repeated header (= file line 1)
                return 1 if i == 0 else chunk["line_start"] + i - 1
            return chunk["line_start"] + i
    return chunk["line_start"]  # quote spans lines; fall back to the chunk start


def write_ledger(run_dir: Path, facts: list[dict]) -> None:
    with (run_dir / "ledger.jsonl").open("w", encoding="utf-8") as f:
        for fact in facts:
            f.write(json.dumps(fact, ensure_ascii=False) + "\n")


def read_ledger(run_dir: Path) -> list[dict]:
    path = run_dir / "ledger.jsonl"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def fact_text(f: dict) -> str:
    """All text of a fact that may support a number in an output (claim, quote, date, listed numbers)."""
    return " ".join([f["claim"], f["quote"], f.get("date") or "", " ".join(f"{n['v']:g}" for n in f["numbers"])])


def unsupported_numbers(text: str, allowed_text: str) -> list[float]:
    """Digit figures written in `text` that occur nowhere in `allowed_text` (NF2: every digit must trace to a fact or calc).
    Spelled-out words ("two methods") are prose, not figures; they still count on the allowed side ("ten (10)")."""
    allowed = numbers_in(allowed_text)
    text = _ID_TOKEN.sub(" ", text)  # identifiers such as F-0158, K1, CR-03 or C-K1-base are labels, not figures
    return sorted(n for n in numbers_in(text, words=False) if n not in allowed)
