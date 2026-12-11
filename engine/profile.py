"""Table profiles: what columns and values a CSV has, computed by code, so an agent can choose filters and windows
by selecting from real values instead of guessing (selection, not arithmetic)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

MAX_DISTINCT = 40


def profile_table(path: Path) -> dict:
    warning = None
    try:
        df = pd.read_csv(path)
    except pd.errors.ParserError as e:  # messy file (e.g. an unquoted comma): read what parses and say so
        df = pd.read_csv(path, engine="python", on_bad_lines="skip")
        warning = f"strict parse failed ({str(e)[:80]}); malformed lines were skipped. Do not compute from this table."
    cols = {}
    for c in df.columns:
        s = df[c]
        info: dict = {"dtype": str(s.dtype), "n_empty": int(s.isna().sum())}
        if pd.api.types.is_numeric_dtype(s):
            info.update(min=float(s.min()), max=float(s.max()))
        else:
            vals = sorted(s.dropna().astype(str).unique())
            if len(vals) <= MAX_DISTINCT:
                info["values"] = vals
            else:
                info.update(min=vals[0], max=vals[-1], n_distinct=len(vals))
        cols[c] = info
    prof = {"n_rows": len(df), "columns": cols}
    if warning:
        prof["warning"] = warning
    # first/last date per value of each low-cardinality text column (e.g. which weeks each cohort/source covers)
    date_cols = [c for c, i in cols.items() if "values" in i or "min" in i
                 if isinstance(i.get("min", i.get("values", [""])[0] if i.get("values") else ""), str)
                 and df[c].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}").all()]
    group_cols = [c for c, i in cols.items() if "values" in i and c not in date_cols and len(i["values"]) <= 12]
    if date_cols:
        d = date_cols[0]
        prof["date_column"] = d
        prof["date_range_by_group"] = {g: {str(v): [str(sub[d].min()), str(sub[d].max()), int(sub[d].nunique())]
                                             for v, sub in df.groupby(g)} for g in group_cols}
    return prof


def library_profiles(library: Path, manifest_files: list[dict]) -> dict:
    return {e["file"]: profile_table(library / e["file"]) for e in manifest_files if e["kind"] == "table"}
