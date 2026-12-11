"""Spelled-out numbers ("forty", "one hundred and forty-six", "twenty-five"): one regex fragment that the exposure patterns share, and a parser.

A pattern in config/exposure_patterns.yaml writes `{NUM}` where a count or distance may be given in digits or in words; `expand` turns that into
the real fragment, so every pattern handles both forms the same way.
"""
from __future__ import annotations

import re

_UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
_TEENS = ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "million": 1_000_000, "crore": 10_000_000}

_VALUES = {w: i for i, w in enumerate(_UNITS)} | {w: 10 + i for i, w in enumerate(_TEENS)} | {w: 20 + 10 * i for i, w in enumerate(_TENS)}
_WORD = "|".join(sorted([*_UNITS, *_TEENS, *_TENS, *_SCALES], key=len, reverse=True))
WORDS = rf"(?:{_WORD})(?:[\s-]+(?:and[\s-]+)?(?:{_WORD}))*"
NUM = rf"(?:\d[\d,]*(?:\.\d+)?|(?i:{WORDS}))"          # digits, or number words in any case


def expand(regex: str) -> str:
    """Replace the {NUM} placeholder of a configured pattern with the digits-or-words fragment."""
    return regex.replace("{NUM}", NUM).replace("{WORDS}", rf"(?i:{WORDS})")


def words_to_number(text: str) -> int | None:
    """'one hundred and forty-six' -> 146; digits are parsed too; None if the text is not a number."""
    t = text.strip().lower().replace(",", "")
    if re.fullmatch(r"\d+", t):
        return int(t)
    total = current = 0
    seen = False
    for tok in re.split(r"[\s-]+", t):
        if tok == "and":
            continue
        if tok in _VALUES:
            current += _VALUES[tok]
        elif tok in _SCALES:
            current = max(current, 1) * _SCALES[tok]
            if _SCALES[tok] >= 1000:
                total, current = total + current, 0
        else:
            return None
        seen = True
    return total + current if seen else None
