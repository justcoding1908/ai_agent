"""Human gates H1 and H2, approval records and the locked export. The export fails closed.

- An approval is a line in approvals.jsonl: gate, decision, a NAMED approver, notes, and the SHA-256 of every file approved.
- An approval counts only while the files still hash the same: editing anything after approval invalidates it.
- export() copies to outbox/ only if H1 and H2 are validly approved and every file that must be verified is exactly the
  file the claim verifier wrote. Otherwise it raises and writes nothing.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DECISIONS = ("approve", "reject", "edit")


class ApprovalRequired(RuntimeError):
    pass


CITE_COMMENT = re.compile(r"[ \t]*<!--\s*cites:[^>]*?-->")
CITE_TAG = re.compile(r"[ \t]*\[(?:F|C)-[A-Za-z0-9_.-]+(?:,\s*(?:F|C)-[A-Za-z0-9_.-]+)*\]")


def strip_citation_markup(text: str) -> str:
    """The client-facing form of a verified file: no hidden citation comments and no [F-xxxx] tags. Sources stay in the numbers table."""
    return CITE_TAG.sub("", CITE_COMMENT.sub("", text))


def canonical_name(name: str, known: list[str]) -> str:
    """One spelling per person: reuse the first spelling already on record (case-insensitive); a name typed all lower or all upper
    case is tidied to capitalised words. Whitespace is normalised."""
    n = " ".join(name.split())
    for k in known:
        if k.casefold() == n.casefold():
            return k
    return n.title() if n == n.lower() or n == n.upper() else n


def gate_config() -> dict:
    return yaml.safe_load((ROOT / "config" / "project.yaml").read_text(encoding="utf-8"))["gates"]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def gate_files(run_dir: Path, gate: str, cfg: dict | None = None) -> list[str]:
    """Relative paths covered by a gate (existing optional files and every media file included)."""
    cfg = cfg or gate_config()
    if gate == "H1":
        return list(cfg["h1_files"])
    files = list(cfg["h2_files"]) + [f for f in cfg.get("h2_optional_files", []) if (run_dir / f).exists()]
    media = run_dir / cfg["media_dir"]
    if media.exists():
        files += sorted(p.relative_to(run_dir).as_posix() for p in media.rglob("*") if p.is_file())
    return files


def hashes(run_dir: Path, rels: list[str]) -> dict[str, str]:
    missing = [r for r in rels if not (run_dir / r).is_file()]
    if missing:
        raise ApprovalRequired(f"cannot approve or export: missing files {missing}")
    return {r: _sha(run_dir / r) for r in rels}


def records(run_dir: Path) -> list[dict]:
    path = run_dir / "approvals.jsonl"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []


def normalised_records(run_dir: Path) -> list[dict]:
    """The approval records with each approver written one way (the file itself is an audit log and is never rewritten)."""
    known: list[str] = []
    out = []
    for r in records(run_dir):
        name = canonical_name(r["approver"], known)
        if name not in known:
            known.append(name)
        out.append({**r, "approver": name})
    return out


def record_decision(run_dir: Path, gate: str, decision: str, approver: str, notes: str = "") -> dict:
    """Append a decision for a gate. Approving needs a named person and every gate file to exist."""
    if gate not in ("H1", "H2") or decision not in DECISIONS:
        raise ValueError(f"gate must be H1/H2 and decision one of {DECISIONS}")
    if not approver or not approver.strip():
        raise ApprovalRequired("a named approver is required: there is no auto-approval")
    if not re.fullmatch(r"[^\W\d_][\w .'\-]*", approver.strip()):
        raise ApprovalRequired(f"approver must be a person's name (letters, spaces, . ' -), not a placeholder: {approver.strip()!r}")
    cfg = gate_config()
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run_id": run_dir.name, "gate": gate,
           "decision": decision, "approver": canonical_name(approver, [r["approver"] for r in normalised_records(run_dir)]), "notes": notes}
    if decision == "approve":
        if gate == "H2" and not is_approved(run_dir, "H1"):
            raise ApprovalRequired("H2 cannot be approved before H1 is validly approved")
        if gate == "H2":
            # bind H2 to the exact H1 approval it was given on: a later H1 re-approval of changed analysis cancels this H2
            rec["h1_basis"] = _last_decision(run_dir, "H1")["files"]
        files = gate_files(run_dir, gate, cfg)
        if gate == "H2":
            media = [f for f in files if f.startswith(cfg["media_dir"]) and not f.endswith("media_manifest.json")]  # the manifest is not an asset
            if len(media) < cfg["media_min"]:
                raise ApprovalRequired(f"H2 needs at least {cfg['media_min']} media assets, found {len(media)}")
        rec["files"] = hashes(run_dir, files)
    with (run_dir / "approvals.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def _last_decision(run_dir: Path, gate: str) -> dict | None:
    return next((r for r in reversed(records(run_dir)) if r["gate"] == gate), None)


def is_approved(run_dir: Path, gate: str) -> bool:
    """True only if the latest decision for the gate is 'approve' and every approved file is byte-identical now.
    H2 also needs a valid H1 that is the very approval H2 was given on (same H1 file hashes): if the analysis changed and H1 was
    approved again, the earlier H2 no longer counts. An H2 record without that binding fails closed."""
    last = _last_decision(run_dir, gate)
    if not last or last["decision"] != "approve":
        return False
    if not all((run_dir / rel).is_file() and _sha(run_dir / rel) == h for rel, h in last["files"].items()):
        return False
    if gate == "H2":
        if not is_approved(run_dir, "H1") or last.get("h1_basis") != _last_decision(run_dir, "H1")["files"]:
            return False
    return True


def dangling_citations(run_dir: Path) -> list[str]:
    """Ids cited by verified claims (claims.json) that no longer exist in the ledger or calc log: the pack is stale."""
    claims = json.loads((run_dir / "claims.json").read_text(encoding="utf-8")) if (run_dir / "claims.json").exists() else {}
    calc = {c["calc_id"] for c in json.loads((run_dir / "calc_log.json").read_text(encoding="utf-8"))} if (run_dir / "calc_log.json").exists() else set()
    led = run_dir / "ledger.jsonl"
    facts = {json.loads(l)["fact_id"] for l in led.read_text(encoding="utf-8").splitlines() if l.strip()} if led.exists() else set()
    return sorted({f"{doc}: {i}" for doc, items in claims.items() for c in items for i in c.get("cites", []) if i not in facts and i not in calc})


def require_h1(run_dir: Path, stage: str) -> None:
    """Fail closed: the writing stages (writer, media, approval packager, claim verifier) may not run, or write anything,
    unless this run has a valid H1 approval (an 'approve' record whose files are byte-identical now)."""
    if not is_approved(run_dir, "H1"):
        raise ApprovalRequired(f"{stage} refused: run '{run_dir.name}' has no valid H1 approval (missing, rejected, or the approved "
                               f"files changed since). Nothing is written before H1 is approved.")


def status(run_dir: Path) -> str:
    """'awaiting_H1' | 'awaiting_H2' | 'approved' (both gates valid) | 'rejected'."""
    last = records(run_dir)[-1] if records(run_dir) else None
    if last and last["decision"] == "reject":
        return "rejected"
    if not is_approved(run_dir, "H1"):
        return "awaiting_H1"
    return "approved" if is_approved(run_dir, "H2") else "awaiting_H2"


def export(run_dir: Path, outbox: Path) -> Path:
    """Copy the approved, verified pack to outbox/<run_id>/. Raises ApprovalRequired (and writes nothing) unless everything holds."""
    cfg = gate_config()
    if not is_approved(run_dir, "H1"):
        raise ApprovalRequired("H1 is not approved (or files changed since approval)")
    if not is_approved(run_dir, "H2"):
        raise ApprovalRequired("H2 is not approved (or files changed since approval)")
    verified = json.loads((run_dir / "verified.json").read_text(encoding="utf-8")) if (run_dir / "verified.json").exists() else {}
    for rel in cfg["verified_files"]:
        p = run_dir / rel
        if p.exists() and verified.get(p.name) != _sha(p):
            raise ApprovalRequired(f"{rel} was not produced by the claim verifier (or was edited after it): re-run the verifier")
    if dangling := dangling_citations(run_dir):
        raise ApprovalRequired(f"the pack cites ids that no longer exist in the ledger or calc log (stale after a re-run): {dangling[:5]}; "
                               "re-run the writing stages and the verifier")
    files =gate_files(run_dir, "H1", cfg) + gate_files(run_dir, "H2", cfg)
    manifest = hashes(run_dir, files)
    dest = outbox / run_dir.name
    if dest.exists():
        raise ApprovalRequired(f"{dest} already exists: exports are never overwritten")
    tmp = outbox / f".{run_dir.name}.partial"  # copy aside, then rename: a failed export never leaves a half pack in outbox/
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        delivered = {}
        for rel in files:
            target = tmp / Path(rel).relative_to("outputs")
            target.parent.mkdir(parents=True, exist_ok=True)
            if rel.endswith(".md"):   # the approved file keeps its hidden citations for tracing; the pack that leaves has none
                target.write_text(strip_citation_markup((run_dir / rel).read_text(encoding="utf-8")), encoding="utf-8")
            else:
                shutil.copy2(run_dir / rel, target)
            delivered[rel] = _sha(target)
        exported = {"run_id": run_dir.name, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "approvals": [r for r in normalised_records(run_dir) if r["decision"] == "approve"], "files": manifest,
                    "delivered": delivered, "note": "files = hashes of the approved (verified) files; delivered = hashes of what was copied (markdown without citation markup)"}
        (tmp / "export_manifest.json").write_text(json.dumps(exported, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.rename(dest)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest
