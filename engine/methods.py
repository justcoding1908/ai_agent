"""Deterministic method-change detection on raw tables (no LLM).

A numeric series whose *source / method / cohort* column changes value is a series whose figures are not comparable across the
change (a hand-kept register versus automated capture; an old cohort versus a new one). This module finds such columns, says
whether the values SWITCH over time (disjoint date ranges: before/after) or OVERLAP (segments reported side by side), and tells the
metrics stage whether a baseline and a final window come from the same value of every such column.
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

DEFAULT_PATTERN = r"source|method|cohort|instrument|register|tool|system"
MAX_DISTINCT = 12
_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?")


def method_columns(df: pd.DataFrame, pattern: str = DEFAULT_PATTERN) -> list[str]:
    return [c for c in df.columns if re.search(pattern, str(c), re.IGNORECASE) and not pd.api.types.is_numeric_dtype(df[c])
            and 1 < df[c].nunique() <= MAX_DISTINCT]


def date_column(df: pd.DataFrame) -> str | None:
    for c in df.columns:
        s = df[c].dropna().astype(str)
        if len(s) and s.str.match(_DATE).all():
            return c
    return None


def column_change(df: pd.DataFrame, col: str, date_col: str | None) -> dict:
    """How the values of `col` relate in time: 'switch' (disjoint ranges, with the date of the switch) or 'segments' (overlapping)."""
    values = sorted(df[col].dropna().astype(str).unique())
    out = {"column": col, "values": values, "kind": "segments", "switch_date": None, "ranges": {}}
    if not date_col:
        return out
    g = df.groupby(df[col].astype(str))[date_col].agg(["min", "max"]).sort_values("min")
    out["ranges"] = {v: [str(r["min"]), str(r["max"])] for v, r in g.iterrows()}
    rows = list(g.itertuples())
    if all(rows[i].max < rows[i + 1].min for i in range(len(rows) - 1)):
        out["kind"], out["switch_date"] = "switch", str(rows[1].min)
    return out


def detect_series_changes(library: Path, manifest_files: list[dict], pattern: str = DEFAULT_PATTERN) -> list[dict]:
    """Every table whose method-like column takes more than one value, with whether it switches or overlaps."""
    found = []
    for e in manifest_files:
        if e.get("kind") != "table":
            continue
        try:
            df = pd.read_csv(Path(library) / e["file"])
        except (pd.errors.ParserError, OSError):
            continue
        dc = date_column(df)
        for col in method_columns(df, pattern):
            found.append({"file": e["file"], "date_column": dc, **column_change(df, col, dc)})
    return found


def window_values(sel: pd.DataFrame, cols: list[str]) -> dict[str, list[str]]:
    return {c: sorted(sel[c].dropna().astype(str).unique()) for c in cols if c in sel.columns}


def compare_windows(df: pd.DataFrame, base_sel: pd.DataFrame, final_sel: pd.DataFrame, pattern: str = DEFAULT_PATTERN) -> dict:
    """Do two windows of one table come from the same value of every method-like column, and is either window itself mixed?"""
    cols = method_columns(df, pattern)
    dc = date_column(df)
    switching = {c for c in cols if column_change(df, c, dc)["kind"] == "switch"}
    b, f = window_values(base_sel, cols), window_values(final_sel, cols)
    differ = [{"column": c, "baseline_values": b[c], "final_values": f[c]} for c in cols if b.get(c) != f.get(c)]
    mixed = [{"window": name, "column": c, "values": vals[c]} for name, vals in (("baseline", b), ("final", f)) for c in switching
             if len(vals.get(c, [])) > 1]
    return {"differ": differ, "mixed": mixed}
