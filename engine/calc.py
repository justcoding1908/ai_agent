"""Deterministic calculation tools. The LLM never does arithmetic: it picks a function by name and gives arguments;
every number in any output comes from here and is written to calc_log.json with its inputs, filter, rows and result.

Table functions read a CSV from the library and select rows with a plain-data filter (no eval):
    where = {"cohort": "a", "week": {"between": ["2026-01-05", "2026-01-26"]}, "zone": ["x", "y"]}
Operands of arithmetic functions are either the id of an earlier calculation ("C-...") or a literal that must carry
the fact_id it came from: {"value": 12.4, "fact_id": "F-0042"}. Bare numbers are refused.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent


class CalcError(ValueError):
    pass


def _fmt(x: float, decimals: int) -> str:
    return f"{x:,.{decimals}f}"


def _show(x: float, decimals: int, unit: str) -> str:
    """Number plus unit, with a space unless the unit is a symbol like % or already starts with a space."""
    return f"{_fmt(x, decimals)}{'' if not unit or unit[0] in '% ' else ' '}{unit}"


class Calculator:
    def __init__(self, library: Path, run_dir: Path | None = None, facts: dict[str, dict] | None = None):
        self.library = Path(library)
        self.run_dir = run_dir
        self.facts = facts  # ledger by fact_id: when given, a cited literal must be a number that occurs in that fact
        self.log: list[dict] = []
        self._by_id: dict[str, dict] = {}
        if run_dir is not None and (run_dir / "calc_log.json").exists():
            self.log = json.loads((run_dir / "calc_log.json").read_text(encoding="utf-8"))
            self._by_id = {e["calc_id"]: e for e in self.log}

    # ------------------------------------------------------------ plumbing
    def get(self, calc_id: str) -> dict:
        if calc_id not in self._by_id:
            raise CalcError(f"unknown calc_id {calc_id!r}")
        return self._by_id[calc_id]

    def call(self, fn: str, calc_id: str, **args) -> dict:
        """Dispatch by function name (this is how an LLM agent requests a calculation)."""
        if fn not in FUNCTIONS:
            raise CalcError(f"unknown calculation function {fn!r}; allowed: {sorted(FUNCTIONS)}")
        return getattr(self, fn)(calc_id, **args)

    def _record(self, entry: dict) -> dict:
        existing = self._by_id.get(entry["calc_id"])
        if existing:
            if existing["fn"] == entry["fn"] and existing["args"] == entry["args"]:
                return existing  # same request again: idempotent
            raise CalcError(f"calc_id {entry['calc_id']!r} already used for a different calculation")
        self.log.append(entry)
        self._by_id[entry["calc_id"]] = entry
        if self.run_dir is not None:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            (self.run_dir / "calc_log.json").write_text(json.dumps(self.log, indent=2, ensure_ascii=False), encoding="utf-8")
        return entry

    def _load(self, file: str) -> tuple[pd.DataFrame, str]:
        path = (self.library / file).resolve()
        if self.library.resolve() not in path.parents:
            raise CalcError(f"{file!r} is outside the library")
        if not path.exists():
            raise CalcError(f"file not found: {file}")
        sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        return pd.read_csv(path), sha

    @staticmethod
    def _select(df: pd.DataFrame, where: dict | None) -> pd.DataFrame:
        mask = pd.Series(True, index=df.index)
        for col, cond in (where or {}).items():
            if col not in df.columns:
                raise CalcError(f"filter column {col!r} not in table (columns: {list(df.columns)})")
            s = df[col]
            if isinstance(cond, dict):
                for op, v in cond.items():
                    if op == "between":
                        mask &= (s >= v[0]) & (s <= v[1])
                    elif op == "gte":
                        mask &= s >= v
                    elif op == "lte":
                        mask &= s <= v
                    elif op == "gt":
                        mask &= s > v
                    elif op == "lt":
                        mask &= s < v
                    elif op == "ne":
                        mask &= s != v
                    elif op == "contains":
                        mask &= s.astype(str).str.contains(str(v), regex=False)
                    else:
                        raise CalcError(f"unknown filter operator {op!r}")
            elif isinstance(cond, list):
                mask &= s.isin(cond)
            else:
                mask &= s == cond
        sel = df[mask]
        if sel.empty:
            raise CalcError(f"filter selected no rows: {where}")
        return sel

    def _table_entry(self, calc_id, fn, args, file, sha, sel, inputs, result, unit, decimals, derivation, notes=None):
        return self._record({
            "calc_id": calc_id, "fn": fn, "args": args, "file": file, "file_sha256_16": sha,
            "filter": args.get("where") or {}, "rows_used": len(sel),
            "row_lines": [int(i) + 2 for i in sel.index],  # line numbers in the CSV file (header is line 1)
            "inputs": inputs, "result": result, "unit": unit, "display": _show(result, decimals, unit),
            "derivation": derivation, "notes": notes or [],
        })

    # ------------------------------------------------------------ table functions
    def _ratio(self, calc_id, fn, args, file, num, den, where, scale, unit, decimals) -> dict:
        df, sha = self._load(file)
        for c in (num, den):
            if c not in df.columns:
                raise CalcError(f"column {c!r} not in {file}")
        sel = self._select(df, where)
        n, d = float(sel[num].sum()), float(sel[den].sum())
        if d == 0:
            raise CalcError(f"{calc_id}: denominator sum({den}) is 0")
        res = n / d * scale
        deriv = (f"sum({num}) = {_fmt(n, 2)}; sum({den}) = {_fmt(d, 2)}; {_fmt(n, 2)} / {_fmt(d, 2)} x {scale:g} = "
                 f"{res:.4f} over {len(sel)} rows")
        return self._table_entry(calc_id, fn, args, file, sha, sel, {f"sum_{num}": n, f"sum_{den}": d}, res, unit,
                                 decimals, deriv)

    def ratio_sum(self, calc_id: str, file: str, num: str, den: str, where: dict | None = None, scale: float = 100,
                  unit: str = "%", decimals: int = 1) -> dict:
        """sum(num) / sum(den) * scale over the selected rows (a pooled ratio, not an average of ratios)."""
        args = {"file": file, "num": num, "den": den, "where": where, "scale": scale, "unit": unit, "decimals": decimals}
        return self._ratio(calc_id, "ratio_sum", args, file, num, den, where, scale, unit, decimals)

    def rate_per_1000(self, calc_id: str, file: str, num: str, den: str, where: dict | None = None,
                      unit: str = " per 1,000", decimals: int = 2) -> dict:
        """sum(num) / sum(den) * 1000 (e.g. events per 1,000 hours)."""
        args = {"file": file, "num": num, "den": den, "where": where, "unit": unit, "decimals": decimals}
        return self._ratio(calc_id, "rate_per_1000", args, file, num, den, where, 1000, unit, decimals)

    def sum_window(self, calc_id: str, file: str, col: str, where: dict | None = None, unit: str = "",
                   decimals: int = 0) -> dict:
        args = {"file": file, "col": col, "where": where, "unit": unit, "decimals": decimals}
        df, sha = self._load(file)
        sel = self._select(df, where)
        total = float(sel[col].sum())
        return self._table_entry(calc_id, "sum_window", args, file, sha, sel, {f"sum_{col}": total}, total, unit, decimals,
                                 f"sum({col}) = {total:.4f} over {len(sel)} rows")

    def mean_window(self, calc_id: str, file: str, col: str, where: dict | None = None, weight: str | None = None,
                    unit: str = "", decimals: int = 1) -> dict:
        """Mean of `col` over the selected rows; weighted by column `weight` when given."""
        args = {"file": file, "col": col, "where": where, "weight": weight, "unit": unit, "decimals": decimals}
        df, sha = self._load(file)
        sel = self._select(df, where)
        vals = sel[col].dropna()
        if vals.empty:
            raise CalcError(f"{calc_id}: no non-empty values in {col!r}")
        if weight:
            w = sel.loc[vals.index, weight]
            res = float((vals * w).sum() / w.sum())
            inputs = {f"sum_{col}x{weight}": float((vals * w).sum()), f"sum_{weight}": float(w.sum())}
            deriv = f"sum({col} x {weight}) / sum({weight}) = {res:.4f} over {len(vals)} rows"
        else:
            res = float(vals.mean())
            inputs = {f"sum_{col}": float(vals.sum()), "n": int(len(vals))}
            deriv = f"sum({col}) / n = {vals.sum():.4f} / {len(vals)} = {res:.4f}"
        return self._table_entry(calc_id, "mean_window", args, file, sha, sel.loc[vals.index], inputs, res, unit, decimals, deriv)

    def median_window(self, calc_id: str, file: str, col: str, where: dict | None = None, unit: str = "",
                      decimals: int = 1) -> dict:
        """Median of `col` over the selected rows. NOTE: a median of weekly medians is not the median of the underlying events."""
        args = {"file": file, "col": col, "where": where, "unit": unit, "decimals": decimals}
        df, sha = self._load(file)
        sel = self._select(df, where)
        vals = sel[col].dropna()
        res = float(vals.median())
        note = ["rows are pre-aggregated; this is a median of the values in the column, not of the raw events"]
        return self._table_entry(calc_id, "median_window", args, file, sha, sel.loc[vals.index], {"n": int(len(vals))}, res,
                                 unit, decimals, f"median of {len(vals)} values of {col} = {res:.4f}", note)

    def count_rows(self, calc_id: str, file: str, where: dict | None = None, unit: str = "", decimals: int = 0) -> dict:
        """How many rows match the filter (e.g. respondents, or answers of one kind)."""
        args = {"file": file, "where": where, "unit": unit, "decimals": decimals}
        df, sha = self._load(file)
        sel = self._select(df, where)
        n = float(len(sel))
        return self._table_entry(calc_id, "count_rows", args, file, sha, sel, {"rows": int(n)}, n, unit, decimals,
                                 f"{int(n)} rows match the filter", [])

    def duplicate_count(self, calc_id: str, file: str, col: str, where: dict | None = None) -> dict:
        """How many non-empty values of `col` repeat an earlier row's value (a data-quality check, e.g. duplicated comments)."""
        args = {"file": file, "col": col, "where": where}
        df, sha = self._load(file)
        sel = self._select(df, where)
        vals = sel[col].dropna()
        dup = vals[vals.duplicated(keep="first")]
        return self._table_entry(calc_id, "duplicate_count", args, file, sha, sel.loc[vals.index], {"non_empty": int(len(vals)),
                                 "repeats": int(len(dup))}, float(len(dup)), "", 0,
                                 f"{len(dup)} of {len(vals)} non-empty values of {col} repeat an earlier row", [])

    # ------------------------------------------------------------ arithmetic on earlier results / cited facts
    def _operand(self, x) -> tuple[float, str, str | None]:
        """-> (value, description, fact_id or calc_id)."""
        if isinstance(x, str):
            e = self.get(x)
            return float(e["result"]), f"{x} ({e['display']})", x
        if isinstance(x, dict) and "value" in x and x.get("fact_id"):
            if self.facts is not None:
                fact = self.facts.get(x["fact_id"])
                if fact is None:
                    raise CalcError(f"operand cites unknown fact {x['fact_id']!r}")
                from engine.ledger import numbers_in
                if abs(float(x["value"])) not in numbers_in(fact["quote"] + " " + fact["claim"]):
                    raise CalcError(f"value {x['value']} does not occur in fact {x['fact_id']}")
            return float(x["value"]), f"{x['value']} [{x['fact_id']}]", x["fact_id"]
        raise CalcError(f"operand must be a calc_id or {{'value':..., 'fact_id':...}}, got {x!r}")

    def _arith(self, calc_id, fn, operands: list, compute, formula: str, unit: str, decimals: int, args: dict) -> dict:
        ops = [self._operand(o) for o in operands]
        res = float(compute([o[0] for o in ops]))
        return self._record({
            "calc_id": calc_id, "fn": fn, "args": args, "file": None, "filter": {}, "rows_used": 0, "row_lines": [],
            "inputs": {"operands": [{"value": o[0], "source": o[2]} for o in ops]}, "result": res, "unit": unit,
            "display": _show(res, decimals, unit), "derivation": f"{formula.format(*[o[1] for o in ops])} = {res:.4f}",
            "notes": [],
        })

    def pct_change(self, calc_id: str, old, new, decimals: int = 0) -> dict:
        """(new - old) / old * 100. Uses unrounded results of earlier calculations."""
        args = {"old": old, "new": new, "decimals": decimals}
        if self._operand(old)[0] == 0:
            raise CalcError(f"{calc_id}: baseline is 0")
        return self._arith(calc_id, "pct_change", [old, new], lambda v: (v[1] - v[0]) / v[0] * 100,
                           "({1} - {0}) / {0} x 100", "%", decimals, args)

    def difference(self, calc_id: str, a, b, unit: str = "", decimals: int = 1) -> dict:
        """a - b."""
        return self._arith(calc_id, "difference", [a, b], lambda v: v[0] - v[1], "{0} - {1}", unit, decimals,
                           {"a": a, "b": b, "unit": unit, "decimals": decimals})

    def mean_of(self, calc_id: str, values: list, unit: str = "", decimals: int = 1) -> dict:
        """Mean of cited values / earlier results."""
        if not values:
            raise CalcError("mean_of needs at least one value")
        return self._arith(calc_id, "mean_of", values, lambda v: sum(v) / len(v), "mean(" + ", ".join("{%d}" % i for i in range(len(values))) + ")",
                           unit, decimals, {"values": values, "unit": unit, "decimals": decimals})

    def multiply(self, calc_id: str, a, factor, unit: str = "", decimals: int = 1) -> dict:
        """a x factor (e.g. annualise a monthly value, factor cited as a fact)."""
        return self._arith(calc_id, "multiply", [a, factor], lambda v: v[0] * v[1], "{0} x {1}", unit, decimals,
                           {"a": a, "factor": factor, "unit": unit, "decimals": decimals})

    # ------------------------------------------------------------ dates
    def business_days(self, calc_id: str, start: str, n: int, holidays: list[str] | None = None) -> dict:
        """The date n business days after `start` (Mon-Fri, minus listed holidays); the start day itself is not counted."""
        args = {"start": start, "n": n, "holidays": holidays or []}
        hol = {date.fromisoformat(h) for h in args["holidays"]}
        d, left = date.fromisoformat(start), n
        while left > 0:
            d += timedelta(days=1)
            if d.weekday() < 5 and d not in hol:
                left -= 1
        return self._record({
            "calc_id": calc_id, "fn": "business_days", "args": args, "file": None, "filter": {}, "rows_used": 0,
            "row_lines": [], "inputs": {"start": start, "n": n}, "result": d.toordinal(), "unit": "date",
            "display": d.isoformat(), "derivation": f"{n} business days after {start} (weekends and {len(hol)} listed holidays skipped) = {d.isoformat()} ({d.strftime('%A')})",
            "notes": [],
        })


FUNCTIONS = {"ratio_sum", "rate_per_1000", "sum_window", "mean_window", "median_window", "count_rows", "duplicate_count", "pct_change", "difference",
             "mean_of", "multiply", "business_days"}


def render_calc_log_md(log: list[dict]) -> str:
    """Human-readable working for the results sheet (NF3)."""
    lines = []
    for e in log:
        src = f"`{e['file']}` rows {e['rows_used']}" if e["file"] else "cited inputs"
        lines.append(f"- **{e['calc_id']}** `{e['fn']}` -> **{e['display']}**: {e['derivation']} ({src})")
    return "\n".join(lines)
