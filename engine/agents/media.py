"""A8 Media maker: verified numbers + ledger facts -> outputs/media/ (at least three assets) + media_manifest.json.

Assets are chosen from the industry rule table (config/industry_media.yaml), never one template. They are drawn, not
photographed: no AI-made photo, person or logo. Rules enforced in code:
  - a statement is drawn only if a ledger fact supports it (and it is then cited in the manifest);
  - every number shown is a calculator display (calc_log.json) or a number in a cited fact;
  - illustrations are labelled "Illustration"; charts of verified numbers say so;
  - every asset is re-scanned before it can reach a human gate (banned/identifying strings, patterns, jargon, unsupported
    figures, stray image metadata, and an OCR pass over the finished PNGs); an asset that fails is removed and logged.
Palette and marks follow the data-viz method (one-hue ordinal ramp, hairline grid, text in ink tokens, no dual axes).
"""
from __future__ import annotations

import argparse
import html
import io
import json
import re
import shutil
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import yaml  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Circle, FancyBboxPatch, Rectangle  # noqa: E402
from PIL import Image  # noqa: E402

from engine import gates, llm, numwords  # noqa: E402
from engine.calc import Calculator  # noqa: E402
from engine.ledger import fact_text, numbers_in, read_ledger, unsupported_numbers  # noqa: E402
from engine.redact import is_excluded, load_writer_config  # noqa: E402
from engine.runio import add_refusals, log_stage  # noqa: E402
from engine.schemas import ImagesOutput  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
SURFACE, INK, INK2, MUTED, GRID, AXIS = "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7"
RAMP = ["#86b6ef", "#3987e5", "#1c5cab"]          # validated ordinal ramp, steps 250 / 400 / 550
TINT, EDGE = "#cde2fb", "#256abf"                  # step 100 fill, step 500 outline


class MediaError(RuntimeError):
    pass


# ------------------------------------------------------------------ inputs
def load_cfg(path: Path | None = None) -> dict:
    """The media rule table and wording; a project passes its own file (project.yaml: media_config)."""
    return yaml.safe_load((path or ROOT / "config" / "industry_media.yaml").read_text(encoding="utf-8"))


def choose_industry(text: str, cfg: dict) -> dict:
    """The industry row whose keywords occur most in the descriptor + vendor profile; the default row if none does."""
    scored = [(sum(text.lower().count(k) for k in row["keywords"]), row) for row in cfg["industries"]]
    best = max(scored, key=lambda t: t[0])
    if best[0] == 0:
        return {"key": "generic", "assets": cfg["default_assets"], "showcase": "default set", "watch_out": ""}
    return best[1]


def find_facts(facts: list[dict], pattern: str, n: int = 2) -> list[str]:
    rx = re.compile(pattern, re.IGNORECASE)
    return [f["fact_id"] for f in facts if rx.search(f["claim"] + " " + f["quote"])][:n]


COMBINED = re.compile(r"combined|all groups|blended", re.IGNORECASE)


def point_of(m: dict) -> dict | None:
    """(value, display, cite) of a measurement that may be shown: a signed headline, a calculation that agrees with the signed
    source, or a value cited from a fact. Context figures and recalculations that missed the signed figure are never shown."""
    if re.match(r"context|working note|comparison only", m["label"], re.I):
        return None
    if m.get("headline"):
        h = m["headline"]
        return {"value": h["value"], "display": h["display"], "cite": h["fact_id"]}
    if m.get("entry") and not m.get("signed_mismatch"):
        return {"value": m["entry"]["result"], "display": m["entry"]["display"], "cite": m["calc_id"]}
    if m.get("cited"):
        from engine.agents.metrics import cited_display
        return {"value": m["cited"]["value"], "display": cited_display(m["cited"]), "cite": m["cited_fact_id"]}
    return None


def group_of(m: dict) -> str:
    """The segment a measurement is filtered to (e.g. a cohort value), as a short tag; '' if none."""
    vals = [str(v) for k, v in (m.get("filter") or {}).items() if isinstance(v, str) and not re.search(r"date|week|day|month", k, re.I)]
    return ", ".join(vals)


def stage_points(card: dict, labels: dict, latest_pattern: str) -> list[dict]:
    """Baseline and final of a result card plus EVERY latest-period measurement (one per group, each tagged with its group, so a
    reader never sees one cohort's latest figure as if it were the whole). Blended 'all groups' figures are not plotted."""
    pts = []
    for stage, role in (("baseline", "baseline"), ("final", "final")):
        m = next((m for m in card["measurements"] if m["role"] == role and point_of(m)), None)
        if m:
            pts.append({"stage": stage, "name": labels[stage], "group": "", **point_of(m)})
    for m in card["measurements"]:
        if m["role"] == "other" and re.search(latest_pattern, m["label"], re.I) and not COMBINED.search(m["label"]) and (pt := point_of(m)):
            pts.append({"stage": "latest", "name": labels["latest"], "group": group_of(m), **pt})
    return pts


# ------------------------------------------------------------------ drawing helpers
class Sheet:
    """A matplotlib figure that remembers every string it draws (for the scan) and saves a metadata-free PNG."""

    def __init__(self, w: float, h: float):
        self.fig = plt.figure(figsize=(w, h), facecolor=SURFACE)
        self.drawn: list[str] = []
        self.labels: list[str] = []   # deliberately drawn text (checked for unsupported figures); tick labels are not

    def text(self, ax, x, y, s, size=10, color=INK, weight="normal", ha="left", va="center", figure=False, **kw):
        self.drawn.append(s)
        self.labels.append(s)
        return (self.fig.text if figure else ax.text)(x, y, s, fontsize=size, color=color, fontweight=weight, ha=ha, va=va, **kw)

    def save(self, path: Path) -> None:
        buf = io.BytesIO()
        self.fig.savefig(buf, format="png", dpi=200, facecolor=SURFACE)
        plt.close(self.fig)
        buf.seek(0)
        img = Image.open(buf)
        clean = Image.new("RGB", img.size)
        clean.paste(img.convert("RGB"))
        clean.save(path, format="PNG", optimize=True)   # fresh file: no text chunks, no EXIF, no software tag


def _box(sh: Sheet, ax, x, y, w, h, title, sub=None, fill=TINT, edge=EDGE):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.12", fc=fill, ec=edge, lw=1.2))
    sh.text(ax, x + w / 2, y + h * (0.64 if sub else 0.5), title, size=10, weight="bold", ha="center")
    if sub:
        sh.text(ax, x + w / 2, y + h * 0.28, sub, size=8, color=INK2, ha="center")


def _arrow(ax, p, q, style="-|>", ls="-"):
    ax.annotate("", xy=q, xytext=p, arrowprops={"arrowstyle": style, "color": INK2, "lw": 1.4, "ls": ls, "shrinkA": 2, "shrinkB": 2})


def _tag(sh: Sheet, ax, x, y, s="Illustration"):
    ax.add_patch(FancyBboxPatch((x, y), 1.5, 0.42, boxstyle="round,pad=0.02,rounding_size=0.08", fc=SURFACE, ec=MUTED, lw=1))
    sh.text(ax, x + 0.75, y + 0.21, s, size=9, color=INK2, ha="center", weight="bold")


# ------------------------------------------------------------------ asset: results chart (data)
def _short(display: str) -> tuple[str, str]:
    """'5.58 events per 1,000 hours' -> ('5.58', 'events per 1,000 hours'); '68.9%' -> ('68.9%', '%')."""
    m = re.match(r"^(-?[\d,]*\.?\d+)\s*(.*)$", display)
    num, unit = (m.group(1), m.group(2)) if m else (display, "")
    return (num + "%", "%") if unit.startswith("%") else (num, unit)


def target_of(card: dict, by_id: dict) -> tuple[float, str] | None:
    """The level a card's target states (e.g. '>= 90%' -> 90), only if the same number is in a cited target fact."""
    t = card.get("target_text")
    if not t or re.search(r"reduc", t, re.IGNORECASE):
        return None
    m = re.match(r"^\s*([<>≤≥=]+)\s*(\d[\d,]*\.?\d*)", t)
    if not m:
        return None
    level = float(m.group(2).replace(",", ""))
    in_facts = set()
    for i in card.get("target_fact_ids", []):
        in_facts |= numbers_in(fact_text(by_id[i]), words=False)
    return (level, f"target {m.group(1)} {m.group(2)}{'%' if '%' in t[:m.end() + 2] else ''}") if level in in_facts else None


def build_results_chart(ctx: dict, out: Path) -> dict | None:
    cfg = ctx["assets"]
    ch = cfg["chart"]
    panels, omitted = [], []
    for c in ctx["cards"]:
        if (c["kpi_id"] in cfg["chart_kpis"] or not cfg["chart_kpis"]) and c["claim_status"] not in ("refused", "context_only"):
            pts = stage_points(c, cfg["stage_labels"], cfg["latest_pattern"])
            if pts:
                panels.append((c, pts, target_of(c, ctx["by_id"])))
            else:
                omitted.append(re.sub(r"^KPI K\d+:\s*", "", c["title"]))
    if not panels:
        return None
    n, PH, HEAD, FOOT = len(panels), 1.9, 1.15, 0.75
    H = HEAD + PH * n + FOOT
    sh = Sheet(9.6, H)
    sh.text(None, 0.04, 1 - 0.30 / H, ch["title"], size=14, weight="bold", figure=True)
    sh.text(None, 0.04, 1 - 0.60 / H, ch["subtitle"], size=8.5, color=INK2, figure=True)
    used = [s for s in ("baseline", "final", "latest") if any(p["stage"] == s for _, pts, _ in panels for p in pts)]
    handles = [Line2D([0], [0], marker="o", color=SURFACE, markerfacecolor=RAMP[("baseline", "final", "latest").index(s)],
                      markeredgecolor=SURFACE, markeredgewidth=2, markersize=11, label=cfg["stage_labels"][s]) for s in used]
    leg = sh.fig.legend(handles=handles, loc="upper left", ncols=len(handles), frameon=False, fontsize=9,
                        bbox_to_anchor=(0.035, 1 - 0.78 / H))
    for t in leg.get_texts():
        t.set_color(INK2)
        sh.drawn.append(t.get_text())
    data, cites, shown = [], [], []
    for i, (card, pts, target) in enumerate(panels):
        top = H - HEAD - i * PH                                  # inches from the bottom of the figure
        ax = sh.fig.add_axes([0.05, (top - 0.50 - 0.85) / H, 0.90, 0.85 / H], facecolor=SURFACE)
        vals = [p["value"] for p in pts] + ([target[0]] if target else [])
        ax.set_xlim(0, max(vals) * 1.15)
        ax.set_ylim(0, 1)
        ax.set_yticks([])
        for sp in ("top", "right", "left"):
            ax.spines[sp].set_visible(False)
        ax.spines["bottom"].set_color(AXIS)
        ax.tick_params(axis="x", colors=MUTED, labelsize=8, length=0, pad=4)
        ax.grid(axis="x", color=GRID, lw=1)
        ax.set_axisbelow(True)
        xs = [p["value"] for p in pts]
        if len(xs) > 1:
            ax.plot([min(xs), max(xs)], [0.5, 0.5], color=AXIS, lw=2, solid_capstyle="round", zorder=2)
        unit = ""
        for k, p in enumerate(pts):
            ax.scatter([p["value"]], [0.5], s=150, color=RAMP[("baseline", "final", "latest").index(p["stage"])], edgecolor=SURFACE,
                       linewidth=2, zorder=3)
            num, unit = _short(p["display"])
            if p.get("group") and p["stage"] == "latest":
                num = f"{num} ({p['group']})"
            sh.text(ax, p["value"], 0.5 + (0.32 if k % 2 == 0 else -0.32), num, size=9, ha="center", weight="bold",
                    bbox={"fc": SURFACE, "ec": "none", "pad": 1.5}, zorder=5)   # backing keeps a target line from striking through it
            cites.append(p["cite"])
            shown.append(p["display"])
            data.append({"result": card["title"], "stage": p["name"] + (f" ({p['group']})" if p.get("group") else ""), "value": p["display"]})
        title = re.sub(r"^KPI K\d+:\s*", "", card["title"])
        sh.text(None, 0.05, (top - 0.14) / H, title, size=10.5, weight="bold", figure=True)
        if unit and unit != "%":
            sh.text(None, 0.05, (top - 0.36) / H, unit, size=8, color=INK2, figure=True)
        if target is not None:
            ax.axvline(target[0], color=INK2, lw=1, zorder=1)
            sh.text(ax, target[0], 1.1, target[1], size=8, color=INK2, ha="center", transform=ax.get_xaxis_transform())
            shown.append(target[1])
        if card["status"] != "n/a":
            sh.text(None, 0.95, (top - 0.14) / H, ch["status_prefix"] + ("met ✓" if card["status"] == "met" else "not met ✗"),
                    size=9, color=INK2, ha="right", figure=True)
            cites += card["status_fact_ids"]
    foot = ch["footer"]
    if omitted:
        foot2 = "Not charted: " + ", ".join(omitted) + " " + ch["omitted_note"]
        sh.text(None, 0.04, 0.42 / H, foot2, size=7.5, color=INK2, figure=True)
    sh.text(None, 0.04, 0.18 / H, foot, size=7.5, color=MUTED, figure=True)
    path = out / "m4_results_before_after.png"
    sh.save(path)
    return {"file": path.name, "title": ch["title"], "reader": ch["reader"], "format": "chart (PNG)",
            "label": "Chart of verified numbers", "cites": sorted(set(cites)), "numbers": shown, "drawn": sh.drawn, "labels": sh.labels, "data": data}


# ------------------------------------------------------------------ asset: architecture illustration
def _edge_points(a: dict, b: dict) -> tuple[tuple[float, float], tuple[float, float]]:
    """Connect two boxes by the facing sides of their centres."""
    ax_, ay_, bx_, by_ = a["x"] + a["w"] / 2, a["y"] + a["h"] / 2, b["x"] + b["w"] / 2, b["y"] + b["h"] / 2
    if abs(bx_ - ax_) >= abs(by_ - ay_):
        return ((a["x"] + a["w"], ay_), (b["x"], by_)) if bx_ > ax_ else ((a["x"], ay_), (b["x"] + b["w"], by_))
    return ((ax_, a["y"] + a["h"]), (bx_, b["y"])) if by_ > ay_ else ((ax_, a["y"]), (bx_, b["y"] + b["h"]))


def build_architecture(ctx: dict, out: Path) -> dict | None:
    a = ctx["assets"].get("architecture")
    if not a:
        return None
    found = {n["key"]: find_facts(ctx["facts"], n["pattern"]) for n in a["nodes"]}
    have = {k for k, v in found.items() if v}
    if not all(n["key"] in have for n in a["nodes"] if n.get("required")):
        return None
    sh = Sheet(10, 5.8)
    ax = sh.fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 6.2)
    ax.axis("off")
    sh.text(ax, 0.3, 5.85, a["title"], size=14, weight="bold")
    _tag(sh, ax, 10.2, 5.65)
    if b := a.get("boundary"):
        ax.add_patch(FancyBboxPatch((b["x"], b["y"]), b["w"], b["h"], boxstyle="round,pad=0.02,rounding_size=0.15", fc="none", ec=EDGE, lw=1.4,
                                    ls=(0, (5, 4))))
        sh.text(ax, b["label_x"], b["label_y"], b["label"], size=9, color=INK2, weight="bold")
    drawn = {}
    for n in a["nodes"]:
        if n["key"] in have:
            plain = n.get("style") == "plain"
            _box(sh, ax, n["x"], n["y"], n["w"], n["h"], n["title"], n.get("sub"), **({"fill": SURFACE, "edge": MUTED} if plain else {}))
            drawn[n["key"]] = n
    for e in a.get("edges", []):
        if e["from"] in drawn and e["to"] in drawn:
            _arrow(ax, *_edge_points(drawn[e["from"]], drawn[e["to"]]), ls="--" if e.get("style") == "dashed" else "-")
    sh.text(ax, 0.3, 0.25, a["footer"], size=7.5, color=MUTED)
    path = out / "m3_architecture.png"
    sh.save(path)
    return {"file": path.name, "title": a["title"], "reader": a["reader"], "format": "diagram (PNG)", "label": "Illustration",
            "cites": sorted({i for k in have for i in found[k]}), "numbers": [], "drawn": sh.drawn, "labels": sh.labels, "data": []}


# ------------------------------------------------------------------ asset: day on the line illustration
def _icon(ax, icon, cx, cy):
    c = RAMP[2]
    if icon == "lens":
        ax.add_patch(Rectangle((cx - 0.35, cy - 0.2), 0.7, 0.4, fc=c, ec="none"))
        ax.add_patch(Circle((cx + 0.45, cy), 0.14, fc=c, ec="none"))
    elif icon == "phone":
        ax.add_patch(FancyBboxPatch((cx - 0.22, cy - 0.35), 0.44, 0.7, boxstyle="round,pad=0.01,rounding_size=0.06", fc=c, ec="none"))
        ax.add_patch(Rectangle((cx - 0.14, cy - 0.2), 0.28, 0.32, fc=SURFACE, ec="none"))
    elif icon == "screen":
        ax.add_patch(Rectangle((cx - 0.4, cy - 0.12), 0.8, 0.5, fc=c, ec="none"))
        ax.add_patch(Rectangle((cx - 0.06, cy - 0.3), 0.12, 0.18, fc=c, ec="none"))
        ax.add_patch(Rectangle((cx - 0.22, cy - 0.34), 0.44, 0.06, fc=c, ec="none"))
    elif icon == "check":
        ax.add_patch(Circle((cx, cy), 0.36, fc=c, ec="none"))
        ax.plot([cx - 0.16, cx - 0.03, cx + 0.2], [cy, cy - 0.14, cy + 0.14], color=SURFACE, lw=3, solid_capstyle="round")
    else:  # bars
        for k, h in enumerate((0.25, 0.45, 0.65)):
            ax.add_patch(Rectangle((cx - 0.33 + k * 0.24, cy - 0.3), 0.18, h, fc=c, ec="none"))


def card_pick(cards: list[dict], kpi: str, pick: str, latest_pattern: str) -> dict | None:
    """One figure for an annotation. For the latest period: a stated range (two cited values) is shown as a range; otherwise the
    first group's figure, tagged with its group."""
    for c in cards:
        if c["kpi_id"] == kpi and c["claim_status"] not in ("refused", "context_only"):
            if pick == "latest":
                ms = [m for m in c["measurements"] if m["role"] == "other" and re.search(latest_pattern, m["label"], re.I)
                      and not COMBINED.search(m["label"]) and point_of(m)]
                cited = [m for m in ms if not m.get("entry") and m.get("cited")]
                if len(cited) >= 2:
                    a, b = sorted((point_of(m) for m in cited[:2]), key=lambda x: x["value"])
                    return {"display": f"{_short(a['display'])[0]} to {b['display']}", "cite": [a["cite"], b["cite"]]}
                if ms:
                    pt, g = point_of(ms[0]), group_of(ms[0])
                    return {"display": pt["display"] + (f" ({g})" if g else ""), "cite": pt["cite"]}
                return None
            m = next((m for m in c["measurements"] if m["role"] == pick and point_of(m)), None)
            if m:
                pt = point_of(m)
                return {"display": pt["display"], "cite": pt["cite"]}
    return None


def build_day(ctx: dict, out: Path) -> dict | None:
    d = ctx["assets"].get("day")
    if not d:
        return None
    steps = [(s, find_facts(ctx["facts"], s["pattern"])) for s in d["steps"]]
    steps = [(s, ids) for s, ids in steps if ids]
    if len(steps) < 3:
        return None
    ann = {a["step"]: a for a in d.get("annotations", [])}
    sh = Sheet(11, 4.6)
    ax = sh.fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 11)
    ax.set_ylim(0, 4.6)
    ax.axis("off")
    sh.text(ax, 0.3, 4.2, d["title"], size=14, weight="bold")
    _tag(sh, ax, 9.2, 4.0)
    w = 10.4 / len(steps)
    cites, shown = [], []
    for i, (s, ids) in enumerate(steps):
        cx = 0.3 + w * i + w / 2
        ax.add_patch(Circle((cx, 3.45), 0.16, fc=RAMP[1], ec="none"))
        sh.text(ax, cx, 3.45, str(i + 1), size=8, color="#ffffff", ha="center", weight="bold")
        _icon(ax, s["icon"], cx, 2.75)
        sh.text(ax, cx, 1.95, "\n".join(_wrap(s["caption"], 24)), size=9, ha="center", va="top")
        cites += ids
        if i < len(steps) - 1:
            _arrow(ax, (cx + w * 0.34, 2.75), (cx + w * 0.66, 2.75))
        a = ann.get(s["key"])
        got = card_pick(ctx["cards"], a["kpi"], a["pick"], ctx["assets"]["latest_pattern"]) if a else None
        if got:
            ax.add_patch(FancyBboxPatch((cx - w * 0.44, 0.45), w * 0.88, 0.8, boxstyle="round,pad=0.02,rounding_size=0.1", fc=TINT, ec=EDGE, lw=1))
            sh.text(ax, cx, 1.0, "\n".join(_wrap(a["prefix"], 26)), size=7.5, color=INK2, ha="center")
            sh.text(ax, cx, 0.65, got["display"], size=11, ha="center", weight="bold")
            cites += got["cite"] if isinstance(got["cite"], list) else [got["cite"]]
            shown.append(got["display"])
    sh.text(ax, 0.3, 0.15, d["footer"], size=7.5, color=MUTED)
    path = out / "m2_day_on_the_line.png"
    sh.save(path)
    return {"file": path.name, "title": d["title"], "reader": d["reader"], "format": "illustration (PNG)", "label": "Illustration",
            "cites": sorted(set(cites)), "numbers": shown, "drawn": sh.drawn, "labels": sh.labels, "data": []}


def _wrap(s: str, width: int) -> list[str]:
    words, lines, cur = s.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    return lines + [cur]


# ------------------------------------------------------------------ asset: ROI calculator (single HTML file)
CALC_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payback calculator</title>
<style>
:root { color-scheme: light; --surface:#fcfcfb; --page:#f9f9f7; --ink:#0b0b0b; --ink2:#52514e; --muted:#898781; --grid:#e1e0d9; --accent:#256abf; --tint:#cde2fb; --ok:#006300; }
@media (prefers-color-scheme: dark) { :root:where(:not([data-theme="light"])) { color-scheme: dark; --surface:#1a1a19; --page:#0d0d0d; --ink:#f0efec; --ink2:#c3c2b7; --grid:#2c2c2a; --accent:#3987e5; --tint:#183a66; --ok:#0ca30c; } }
:root[data-theme="dark"] { color-scheme: dark; --surface:#1a1a19; --page:#0d0d0d; --ink:#f0efec; --ink2:#c3c2b7; --grid:#2c2c2a; --accent:#3987e5; --tint:#183a66; --ok:#0ca30c; }
* { box-sizing: border-box; }
body { margin:0; background:var(--page); color:var(--ink); font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }
main { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 1.5rem; margin: 0 0 4px; } h2 { font-size: 1.05rem; margin: 0 0 12px; }
p.lead, .note, .hint { color: var(--ink2); } .note, .hint { font-size: .875rem; }
.card { background: var(--surface); border: 1px solid var(--grid); border-radius: 12px; padding: 16px; margin: 16px 0; }
.grid { display: grid; gap: 12px; grid-template-columns: 1fr; } @media (min-width: 640px) { .grid { grid-template-columns: 1fr 1fr; } }
label { display:block; font-weight:600; font-size:.9rem; margin-bottom:4px; }
input[type=number] { width:100%; padding:10px 12px; font:inherit; color:var(--ink); background:var(--surface); border:1px solid var(--muted); border-radius:8px; }
input:focus-visible, button:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
button { font:inherit; padding:8px 12px; border-radius:8px; border:1px solid var(--accent); background:var(--tint); color:var(--ink); cursor:pointer; }
.out { display:grid; gap:12px; grid-template-columns: repeat(auto-fit,minmax(200px,1fr)); }
.stat .v { font-size: 1.6rem; font-weight: 650; } .stat .l { color: var(--ink2); font-size: .85rem; }
table { width:100%; border-collapse: collapse; font-size:.9rem; } th,td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--grid); font-variant-numeric: tabular-nums; }
.tag { display:inline-block; font-size:.75rem; font-weight:700; padding:2px 8px; border:1px solid var(--muted); border-radius:999px; color:var(--ink2); }
</style></head>
<body><main>
<h1>Payback calculator</h1>
<p class="lead">Enter your own numbers. The sums run in your browser; nothing is sent anywhere. <span class="tag">Calculator: example values are labelled</span></p>

<section class="card" aria-labelledby="in">
<h2 id="in">Your numbers</h2>
<div class="grid">
<div><label for="cost">Monthly cost of the problem today</label><input id="cost" type="number" min="0" step="any" inputmode="decimal" placeholder="your currency per month"></div>
<div><label for="red">Reduction you expect (%)</label><input id="red" type="number" min="0" max="100" step="any" inputmode="decimal" placeholder="for example from the example below"></div>
<div><label for="share">Share you credit to the system (%)</label><input id="share" type="number" min="0" max="100" step="any" inputmode="decimal" value="50"><div class="hint">Illustrative starting point. When several changes helped, credit only a share.</div></div>
<div><label for="capex">One-off project cost</label><input id="capex" type="number" min="0" step="any" inputmode="decimal" placeholder="your currency"></div>
<div><label for="opex">Yearly running cost</label><input id="opex" type="number" min="0" step="any" inputmode="decimal" placeholder="your currency per year"></div>
</div>
__EXAMPLE_BUTTON__
</section>

<section class="card" aria-labelledby="res"><h2 id="res">Your result</h2>
<div class="out" aria-live="polite">
<div class="stat"><div class="v" id="m">-</div><div class="l">saving per month</div></div>
<div class="stat"><div class="v" id="y">-</div><div class="l">net saving per year (after running cost)</div></div>
<div class="stat"><div class="v" id="p">-</div><div class="l">payback in months</div></div>
</div>
<h2 style="margin-top:18px">What if you credit a different share?</h2>
<table><thead><tr><th>Share credited</th><th>Saving per month</th><th>Payback in months</th></tr></thead><tbody id="rows"></tbody></table>
</section>

<section class="card"><h2>How it is calculated</h2>
<p>Saving per month = monthly cost &times; reduction &times; share credited.<br>
Net saving per year = saving per month &times; 12 &minus; yearly running cost.<br>
Payback in months = one-off cost &divide; (net saving per year &divide; 12). If the net saving is not above zero there is no payback.</p>
__EXAMPLE_NOTE__
</section>
</main>
<script>
const $ = id => document.getElementById(id);
const num = id => { const v = parseFloat($(id).value); return Number.isFinite(v) ? v : 0; };
const fmt = x => Number.isFinite(x) ? x.toLocaleString(undefined, {maximumFractionDigits: 1}) : "-";
function compute(share) {
  const monthly = num("cost") * (num("red") / 100) * (share / 100);
  const net = monthly * 12 - num("opex");
  const payback = net > 0 ? num("capex") / (net / 12) : NaN;
  return {monthly, net, payback};
}
function render() {
  const r = compute(num("share"));
  $("m").textContent = fmt(r.monthly); $("y").textContent = fmt(r.net);
  $("p").textContent = r.net > 0 && num("capex") > 0 ? fmt(r.payback) : "no payback";
  $("rows").innerHTML = [25, 50, 75, 100].map(s => { const q = compute(s);
    return `<tr><td>${s}%</td><td>${fmt(q.monthly)}</td><td>${q.net > 0 && num("capex") > 0 ? fmt(q.payback) : "no payback"}</td></tr>`; }).join("");
}
["cost","red","share","capex","opex"].forEach(id => $(id).addEventListener("input", render));
__EXAMPLE_JS__
render();
</script></body></html>
"""


def build_calculator(ctx: dict, out: Path) -> dict:
    """The example reduction comes from a usable money result: baseline (a cited value or a logged calculation) -> final (cited).
    Without an example, the definition of a usable money result (if any) is cited as the formula's basis."""
    example, basis = None, []
    pat = re.compile(ctx["assets"]["roi_money_pattern"], re.IGNORECASE)

    def money(m: dict) -> bool:
        unit = (m.get("cited") or {}).get("unit") or ""
        return bool(pat.search(unit) or (m.get("entry") and pat.search(m["entry"]["display"])))

    for c in ctx["cards"]:
        if c["claim_status"] in ("refused", "context_only"):
            continue
        base = next((m for m in c["measurements"] if m["role"] == "baseline" and money(m) and (m.get("cited") or m.get("entry"))), None)
        fin = next((m for m in c["measurements"] if m["role"] == "final" and money(m) and m.get("cited")), None)
        if not (base and fin):
            basis = basis or (c.get("definition_fact_ids", [])[:1] if any(money(m) for m in c["measurements"]) else [])
            continue
        calc = Calculator(Path("."), ctx["run_dir"], facts=ctx["by_id"])
        old = base["calc_id"] if base.get("entry") else {"value": base["cited"]["value"], "fact_id": base["cited_fact_id"]}
        e = calc.pct_change("C-media-example-reduction", old, {"value": fin["cited"]["value"], "fact_id": fin["cited_fact_id"]})
        est = bool(c["assumption"] or ctx["by_id"].get(fin["cited_fact_id"], {}).get("assumption"))
        cites = [fin["cited_fact_id"], "C-media-example-reduction"] + ([base["calc_id"]] if base.get("entry") else [base["cited_fact_id"]])
        example = {"entry": e, "assumed": est, "averaged": bool(base.get("entry")), "cites": cites + c.get("definition_fact_ids", [])[:1]}
        break
    drawn = ["Payback calculator"]
    if example:
        pct = abs(round(example["entry"]["result"]))
        before = "the average of the months before the project" if example["averaged"] else "a month before the project"
        label = f"In one measured project the monthly cost of the problem fell by {example['entry']['display'].lstrip('-')} between {before} and the latest month"
        label += (" (ASSUMED: the latest month was an estimate)" if example["assumed"] else "") + ". Other changes also helped, so credit only a share."
        btn = '<p><button type="button" id="ex">Use the measured example reduction</button></p>'
        note = f'<p class="note">Example, not your result: {html.escape(label)}.</p>'
        js = f'$("ex").addEventListener("click", () => {{ $("red").value = {pct}; render(); }});'
        drawn.append(label)
        cites, shown = example["cites"], [example["entry"]["display"]]
    else:
        btn, note, js, cites, shown = "", "", "", list(basis), []
    page = CALC_HTML.replace("__EXAMPLE_BUTTON__", btn).replace("__EXAMPLE_NOTE__", note).replace("__EXAMPLE_JS__", js)
    path = out / "m1_roi_calculator.html"
    path.write_text(page, encoding="utf-8")
    visible = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S)
    return {"file": path.name, "title": "Payback calculator", "reader": "buyer", "format": "calculator (single HTML file)",
            "label": "Calculator: no client figures prefilled; the example is labelled", "cites": cites, "numbers": shown,
            "drawn": [html.unescape(re.sub(r"<[^>]+>", " ", visible))], "labels": drawn, "data": []}


BUILDERS = {"roi_calculator": build_calculator, "day_timeline": build_day, "architecture_diagram": build_architecture,
            "results_chart": build_results_chart}


# ------------------------------------------------------------------ re-scan
def scan_texts(texts: list[str], labels: list[str], ctx: dict, allowed_text: str) -> list[str]:
    """Problems found in the strings of an asset (empty list = clean)."""
    problems = []
    blob = " ".join(texts)
    for s in ctx["forbidden"]:
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])", blob, re.IGNORECASE):
            problems.append(f"contains a forbidden identifying string: {s!r}")
    for pat in ctx["banned"]:
        if m := re.search(pat, blob, re.IGNORECASE):
            problems.append(f"contains document jargon: {m.group(0)!r}")
    for p in ctx["patterns"]:
        if p["type"] in ("money_amount",):
            continue
        if m := re.search(numwords.expand(p["regex"]), blob):
            problems.append(f"matches the {p['type']} pattern: {m.group(0)!r}")
    if bad := unsupported_numbers(" ".join(labels), allowed_text):
        problems.append(f"figures not supported by the verified numbers or cited facts: {bad}")
    return problems


def check_png_metadata(path: Path) -> list[str]:
    img = Image.open(path)
    extra = set(img.info) - {"dpi"}
    return ([f"image carries metadata {sorted(extra)}"] if extra else []) + (["image carries EXIF"] if img.getexif() else [])


def ocr_texts(run_dir: Path, pngs: list[Path]) -> dict[str, list[str]]:
    """Read the finished PNGs with the vision model (the same reader used on the client's images)."""
    out = llm.call_json("image_reader", ImagesOutput, {"images": [{"file": p.name, "metadata_summary": {}} for p in pngs]}, run_dir, images=pngs)
    return {i.file: [i.summary] + [e.text_seen or e.description for e in i.elements] for i in out.images}


# ------------------------------------------------------------------ run
def run(run_dir: Path, ocr: bool = True, cfg_path: Path | None = None) -> dict:
    gates.require_h1(run_dir, "media")
    cfg = load_cfg(cfg_path)
    ledger = read_ledger(run_dir)
    rules = json.loads((run_dir / "rules.json").read_text(encoding="utf-8"))
    rm = json.loads((run_dir / "redaction_map.json").read_text(encoding="utf-8"))
    cards = json.loads((run_dir / "results_cards.json").read_text(encoding="utf-8"))
    wcfg = load_writer_config()
    facts = [f for f in ledger if f.get("verified_by") == "quote_match" and f["status"] == "current" and not f.get("refuse_claim")
             and not is_excluded(f, wcfg, writer=True)]
    vendor = " ".join(f["claim"] for f in ledger if f["source_type"] == "vendor_profile")
    industry = choose_industry(f"{rules['parameters'].get('permitted_descriptor') or ''} {vendor}", cfg)
    ex = yaml.safe_load((ROOT / "config" / "exposure_patterns.yaml").read_text(encoding="utf-8"))
    ctx = {"assets": cfg["assets"], "cards": cards, "facts": facts, "by_id": {f["fact_id"]: f for f in ledger}, "run_dir": run_dir,
           "forbidden": [s for s in rm.get("forbidden_strings", []) if len(s.strip()) > 1], "patterns": ex["patterns"],
           "banned": wcfg.get("banned_publish_patterns", []) + wcfg.get("banned_publish_extra", [])}

    out = run_dir / "outputs" / "media"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    built = []
    for asset in industry["assets"]:
        res = BUILDERS[asset](ctx, out)
        if res:
            built.append(res)

    refused, kept = [], []
    for a in built:
        allowed = " ".join([ctx["by_id"][i]["claim"] + " " + ctx["by_id"][i]["quote"] for i in a["cites"] if i in ctx["by_id"]]
                           + [e["display"] for e in json.loads((run_dir / "calc_log.json").read_text(encoding="utf-8")) if e["calc_id"] in a["cites"]]
                           + ["25 50 75 100 12 0 1 2 3 4 5 6 7 8 9 10"])  # calculator scenario shares / months
        problems = scan_texts(a["drawn"], a["labels"], ctx, allowed)
        if a["file"].endswith(".png"):
            problems += check_png_metadata(out / a["file"])
        a["scan"] = {"problems": problems, "ocr": "not run"}
        (refused if problems else kept).append(a)
    if ocr and kept and any(a["file"].endswith(".png") for a in kept):
        pngs = [out / a["file"] for a in kept if a["file"].endswith(".png")]
        try:
            read = ocr_texts(run_dir, pngs)
            for a in list(kept):
                if a["file"] in read:
                    probs = scan_texts(read[a["file"]], [], ctx, "")
                    a["scan"]["ocr"] = f"read {len(read[a['file']])} text items; " + ("clean" if not probs else "PROBLEMS")
                    if probs:
                        a["scan"]["problems"] += [f"OCR: {p}" for p in probs]
                        kept.remove(a)
                        refused.append(a)
        except llm.LLMError as e:
            for a in kept:
                a["scan"]["ocr"] = f"unavailable ({str(e)[:60]}); text-level scan only"
    for a in refused:
        (out / a["file"]).unlink(missing_ok=True)
    add_refusals(run_dir, "media", [{"item": a["file"], "reason": "; ".join(a["scan"]["problems"])} for a in refused])
    manifest = [{k: a[k] for k in ("file", "title", "reader", "format", "label", "cites", "numbers", "data", "scan")} for a in kept]
    (out / "media_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    log_stage(run_dir, "media", industry=industry["key"], n_assets=len(kept), n_refused=len(refused))
    from engine.gates import gate_config

    need = gate_config()["media_min"]
    if len(kept) < need:
        raise MediaError(f"only {len(kept)} assets passed the scan (need {need}); see refusal_log.json")
    return {"industry": industry["key"], "kept": [a["file"] for a in kept], "refused": [a["file"] for a in refused]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A8 Media maker -> outputs/media/")
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--no-ocr", action="store_true")
    args = ap.parse_args(argv)
    res = run(args.run_dir, ocr=not args.no_ocr)
    print(f"industry: {res['industry']}; assets: {res['kept']}; refused: {res['refused']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
