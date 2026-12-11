"""Pure helpers for the Streamlit app (no Streamlit import, so they are unit-tested): the stage table, id lookups, claim lists and
the split of the case study into reader versions. Nothing here is specific to one project."""
from __future__ import annotations

import json
import re
from pathlib import Path

# (stage key in run_log.jsonl, agent, plain-language job, how to summarise its log record)
STAGES = [
    ("ingest", "A0 Ingestor", "Reads every file, cuts it into numbered chunks, works out what kind of document each one is",
     lambda r: f"{r.get('n_files')} files, {r.get('n_chunks')} chunks"),
    ("rulebook", "A1 Rulebook", "Reads the contract first and turns each clause into a rule that can be tested",
     lambda r: f"{r.get('n_rules')} rules"),
    ("facts", "A2 Fact extractor", "Pulls out small facts, each with the file, line and exact quote it came from (the ledger)",
     lambda r: f"{r.get('n_facts')} facts"),
    ("reconcile", "A3 Reconciler", "Finds sources that disagree, ranks them, and records which one lost and why",
     lambda r: f"{r.get('n_conflicts')} conflicts resolved"),
    ("timeline", "A4 Timeline", "Builds the dated story spine, first email to today",
     lambda r: f"{r.get('n_rows')} dated rows"),
    ("metrics", "A5 Metrics analyst", "Picks each result's baseline and window; every number comes from a calculator function, never the model",
     lambda r: f"{r.get('n_cards')} result cards, {r.get('n_calcs')} logged calculations"),
    ("exposure", "A6 Exposure auditor", "Finds identifying details, alone and in combination, and says what to replace them with",
     lambda r: f"{r.get('n_items')} items flagged"),
    ("writer", "A7 Writer", "Writes the gatekeeper, user and buyer versions and the champion note from approved facts only",
     lambda r: f"{r.get('n_facts_shown')} facts offered, {r.get('n_calcs')} calculations"),
    ("media", "A8 Media maker", "Draws the media assets from verified numbers and re-scans each one for identifying details",
     lambda r: f"{r.get('n_assets')} assets"),
    ("approval", "A9 Approval packager", "Builds the message to Corporate Comms (Legal in copy) and the one-page approval sheet",
     lambda r: f"reply by {r.get('reply_by')}"),
    ("verify", "A10 Claim verifier", "Last check: deletes any sentence or number it cannot trace to a fact or calculation",
     lambda r: f"{r.get('n_kept')} sentences kept, {r.get('n_removed')} removed"),
]
POST_H1 = {"writer", "media", "approval", "verify"}

OUTPUTS = [  # the six outputs the brief asks for: (title, files, written before H1?)
    ("1. Story spine", ["outputs/story_spine.md"], True),
    ("2. Results sheet", ["outputs/results_sheet.md"], True),
    ("3. Exposure report", ["outputs/exposure_report.md"], True),
    ("4. Case study (three versions) + champion note", ["outputs/case_study.md", "outputs/champion_note.md"], False),
    ("5. Media pack (at least 3 assets)", ["outputs/media"], False),
    ("6. Approval message + approval sheet", ["outputs/approval_message.md", "outputs/approval_sheet.md"], False),
]


def read_json(run_dir: Path, name: str, default):
    p = run_dir / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def read_jsonl(run_dir: Path, name: str) -> list[dict]:
    p = run_dir / name
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def latest_stage_records(run_dir: Path) -> dict[str, dict]:
    """The most recent log record of each stage (a stage that was re-run keeps its newest numbers)."""
    return {r["stage"]: r for r in read_jsonl(run_dir, "run_log.jsonl")}


def contract_first(run_dir: Path) -> bool:
    """True if the rulebook stage was logged before every other analysis stage."""
    order = [r["stage"] for r in read_jsonl(run_dir, "run_log.jsonl")]
    return "rulebook" in order and all(order.index("rulebook") < order.index(s) for s in order if s not in ("ingest", "rulebook"))


def pipeline_rows(run_dir: Path, h1_ok: bool, h2_ok: bool, exported: bool, gate_notes: dict[str, str]) -> list[dict]:
    """One row per stage, in running order, with the two human gates and the export step in their places."""
    recs = latest_stage_records(run_dir)
    rows = []
    for key, agent, job, summarise in STAGES:
        if key == "writer":
            rows.append({"Step": "H1  Human gate", "What it does": "The delivery lead approves the spine, results sheet and exposure report. Nothing is written before this.",
                         "Status": "approved" if h1_ok else "waiting for a person", "Result": gate_notes.get("H1", "")})
        if key in POST_H1 and not h1_ok:
            status, result = "locked until H1", ""
        elif key in recs:
            status, result = "done", summarise(recs[key])
        else:
            status, result = "not run yet", ""
        rows.append({"Step": agent, "What it does": job, "Status": status, "Result": result})
    rows.append({"Step": "H2  Human gate", "What it does": "The account owner approves the finished pack. Export is blocked until then.",
                 "Status": "approved" if h2_ok else ("waiting for a person" if h1_ok else "locked until H1"), "Result": gate_notes.get("H2", "")})
    rows.append({"Step": "Export to outbox/", "What it does": "Copies the approved, hash-checked files to a local folder. Nothing is ever sent automatically.",
                 "Status": "exported" if exported else ("ready" if h2_ok else "locked until H2"), "Result": ""})
    return rows


def output_rows(run_dir: Path, h1_ok: bool) -> list[dict]:
    rows = []
    for title, files, before_h1 in OUTPUTS:
        made = all((run_dir / f).exists() and (not (run_dir / f).is_dir() or any((run_dir / f).iterdir())) for f in files[:1]) if files else False
        if not before_h1 and not h1_ok:
            status = "locked until H1"
        else:
            status = "made" if made else "not made yet"
        rows.append({"Output": title, "Files": ", ".join(Path(f).name for f in files), "Status": status})
    return rows


def lookup(run_dir: Path, ident: str) -> dict | None:
    """Resolve a fact id (F-0001) or calculation id (C-...) to its record: where it came from or how it was computed."""
    ident = ident.strip()
    if re.fullmatch(r"F-\d{4}", ident, re.IGNORECASE):
        return next(({"kind": "fact", **f} for f in read_jsonl(run_dir, "ledger.jsonl") if f["fact_id"].upper() == ident.upper()), None)
    return next(({"kind": "calc", **c} for c in read_json(run_dir, "calc_log.json", []) if c["calc_id"].lower() == ident.lower()), None)


def claim_options(run_dir: Path) -> dict[str, list[dict]]:
    """Claims of each verified output, as written by the claim verifier (claims.json)."""
    return {name: items for name, items in read_json(run_dir, "claims.json", {}).items() if items}


def claim_label(c: dict, width: int = 110) -> str:
    text = re.sub(r"[|]+", " ", c["text"]).strip()
    text = re.sub(r"\s+", " ", text)
    return f"{c['claim_id']}  {text[:width]}{'…' if len(text) > width else ''}"


def split_case_study(md: str, reader_keys: list[str]) -> dict[str, str] | None:
    """Split the case study at its '## ' headings into the reader versions, in the writer's fixed order (a reader with a file of its own,
    such as the champion note, simply has no section). None if there are more sections than readers or fewer than two."""
    parts = [p for p in re.split(r"(?m)^(?=## )", md) if p.startswith("## ")]
    return dict(zip(reader_keys, parts)) if 2 <= len(parts) <= len(reader_keys) else None


_CITES = re.compile(r"[ \t]*<!--\s*cites:\s*([^>]*?)\s*-->")


def cite_tags(md: str) -> str:
    """Turn the hidden citation comments of a verified file into small grey tags, one per id, for display in the app only.
    (The client-facing export has no citation markup at all.)"""
    def tag(m: re.Match) -> str:
        ids = [i.strip() for i in re.split(r"[,;]", m.group(1)) if i.strip()]
        return " " + " ".join(f":gray-badge[{i}]" for i in ids)
    return _CITES.sub(tag, md)


def stage_label(status: str) -> str:
    return {"awaiting_H1": "Waiting for H1 (delivery lead)", "awaiting_H2": "H1 approved, waiting for H2 (account owner)",
            "approved": "Both gates approved", "rejected": "Rejected, sent back"}.get(status, status)


def refused_cards(run_dir: Path) -> tuple[list[dict], list[dict]]:
    """(claims refused outright, items kept only as background and not presented as results)."""
    cards = read_json(run_dir, "results_cards.json", [])
    return ([c for c in cards if c.get("claim_status") == "refused"], [c for c in cards if c.get("claim_status") == "context_only"])


def extract_project_zip(data: bytes, dest: Path, max_files: int = 2000, max_bytes: int = 500 * 1024 * 1024) -> Path:
    """Unpack an uploaded project .zip into dest (local only) and return the project folder. Refuses paths that escape dest,
    skips OS clutter (__MACOSX, dotfiles), and caps size. If everything sits in one top folder, that folder is returned."""
    import io
    import zipfile

    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"{dest} already has files; use a new run id")
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        members = [m for m in z.infolist() if not m.is_dir() and not any(p.startswith("__MACOSX") or (p.startswith(".") and p not in (".", "..")) for p in Path(m.filename).parts)]
        if not members:
            raise ValueError("the zip contains no files")
        if len(members) > max_files or sum(m.file_size for m in members) > max_bytes:
            raise ValueError("the zip is too large for one project")
        for m in members:
            target = (root / m.filename).resolve()
            if root not in target.parents:
                raise ValueError(f"unsafe path in zip: {m.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(m))
    entries = [p for p in root.iterdir()]
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else root


def check_project_folder(path: Path) -> str | None:
    """Why a folder cannot be used as a project library, or None if it can."""
    if not path.exists() or not path.is_dir():
        return f"folder not found: {path}"
    if not any(p.is_file() for p in path.rglob("*")):
        return f"no files in {path}"
    return None


def valid_run_id(rid: str) -> bool:
    import re
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", rid))


def run_engine_live(root: Path, args: list[str], where) -> int:
    """Run the orchestrator in a subprocess and stream its log into the app (shown in the screen recording)."""
    import subprocess
    import sys as _sys

    log = where.empty()
    lines: list[str] = []
    proc = subprocess.Popen([_sys.executable, "-X", "utf8", "-m", "engine.orchestrator", *args], cwd=root,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    for line in proc.stdout:
        lines.append(line.rstrip())
        log.code("\n".join(lines[-12:]))
    return proc.wait()
