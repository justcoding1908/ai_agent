"""A0 Ingestor (deterministic code): library/ -> chunks.jsonl + manifest.json.

Parses every file into numbered chunks, classifies the source type from content, and reads image metadata
(EXIF incl. GPS). Nothing here knows about any particular project: file names are never used for classification.
File text is data, never instructions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SOURCE_TYPES_PATH = ROOT / "config" / "source_types.yaml"

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
TABLE_EXTS = {".csv", ".tsv"}
CONFIG_EXTS = {".yaml", ".yml", ".json", ".toml", ".ini"}
SCAN_CHARS = 12000
TEXT_CHUNK_CHARS = 1500
TABLE_CHUNK_CHARS = 4000


# ---------------------------------------------------------------- classification
def load_rules(path: Path = SOURCE_TYPES_PATH) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def classify(text: str, ext: str, rules: dict) -> tuple[str, dict]:
    """Return (source_type, scores). Scores are kept in the manifest so a judge can see why."""
    if ext in IMAGE_EXTS:
        return "image", {}
    if ext in CONFIG_EXTS:
        return "config_file", {}
    header = text.split("\n", 1)[0] if ext in TABLE_EXTS else ""
    body = text[:SCAN_CHARS]
    scores: dict[str, int] = {}
    for rule in rules["rules"]:
        if (rule["scope"] == "header") != (ext in TABLE_EXTS):
            continue
        target = header if rule["scope"] == "header" else body
        hits = sum(1 for p in rule["any"] if re.search(p, target, re.IGNORECASE | re.MULTILINE))
        scores[rule["type"]] = hits
    best, best_score = None, 0
    for rule in rules["rules"]:  # rule order breaks ties
        s = scores.get(rule["type"], 0)
        if s >= rule["min"] and s > best_score:
            best, best_score = rule["type"], s
    return best or rules["extension_fallback"].get(ext, "other"), scores


# ---------------------------------------------------------------- chunking
def chunk_lines(lines: list[str], max_chars: int, header: str | None = None) -> list[dict]:
    """Group lines into chunks, preferring to break at blank lines. Line numbers are 1-based file lines."""
    chunks, buf, start, size = [], [], 1, 0

    def flush(end: int) -> None:
        nonlocal buf, start, size
        body = "\n".join(buf)
        if body.strip():
            text = f"{header}\n{body}" if header else body
            chunks.append({"line_start": start, "line_end": end, "text": text})
        buf, start, size = [], end + 1, 0

    for i, line in enumerate(lines, start=1):
        buf.append(line)
        size += len(line) + 1
        at_break = header is not None or not line.strip()  # table rows have no blank lines: split anywhere
        if (size >= max_chars and at_break) or size >= max_chars * 2:
            flush(i)
    if buf:
        flush(len(lines))
    return chunks


def _json_safe(v):
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace").strip("\x00")
    if isinstance(v, (tuple, list)):
        return [_json_safe(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    try:
        return float(v)  # PIL IFDRational
    except (TypeError, ValueError):
        return str(v)


def _gps_to_decimal(gps: dict) -> dict | None:
    try:
        def conv(dms, ref):
            d, m, s = (float(x) for x in dms)
            val = d + m / 60 + s / 3600
            return -val if ref in ("S", "W") else val
        return {"lat": round(conv(gps[2], gps[1]), 5), "lon": round(conv(gps[4], gps[3]), 5)}
    except (KeyError, TypeError, ValueError):
        return None


def read_image_meta(path: Path) -> dict:
    from PIL import ExifTags, Image

    with Image.open(path) as img:
        meta = {"format": img.format, "width": img.width, "height": img.height, "mode": img.mode}
        exif = img.getexif()
        tags = {ExifTags.TAGS.get(k, str(k)): _json_safe(v) for k, v in exif.items()}
        gps_ifd = exif.get_ifd(0x8825) if exif else {}
        gps = {ExifTags.GPSTAGS.get(k, str(k)): _json_safe(v) for k, v in gps_ifd.items()}
        meta["exif"] = tags
        meta["exif_gps_raw"] = gps
        meta["exif_gps_decimal"] = _gps_to_decimal(dict(gps_ifd)) if gps_ifd else None
        # PNG text chunks and other embedded info
        meta["embedded_info"] = {k: _json_safe(v) for k, v in img.info.items()
                                  if k not in ("exif", "icc_profile") and isinstance(v, (str, int, float))}
    meta["has_exif"] = bool(meta["exif"])
    meta["has_gps"] = meta["exif_gps_decimal"] is not None or bool(meta["exif_gps_raw"])
    return meta


# ---------------------------------------------------------------- run
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ingest(library: Path, out_dir: Path, run_id: str) -> dict:
    rules = load_rules()
    files = sorted(p for p in library.rglob("*") if p.is_file() and not any(part.startswith(".") for part in p.relative_to(library).parts))
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_files, all_chunks = [], []
    for path in files:
        rel = path.relative_to(library).as_posix()
        ext = path.suffix.lower()
        entry = {"file": rel, "ext": ext, "bytes": path.stat().st_size, "sha256": sha256_file(path)}

        if ext in IMAGE_EXTS:
            meta = read_image_meta(path)
            entry.update(kind="image", source_type="image", scores={}, n_lines=0)
            pieces = [{"line_start": None, "line_end": None, "text": "", "meta": meta}]
            entry["needs_caption"] = True  # a later vision-LLM step captions/OCRs it
        else:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            lines = text.splitlines()
            source_type, scores = classify(text, ext, rules)
            is_table = ext in TABLE_EXTS
            entry.update(kind="table" if is_table else "text", source_type=source_type, scores=scores, n_lines=len(lines))
            if is_table and lines:
                pieces = chunk_lines(lines[1:], TABLE_CHUNK_CHARS, header=lines[0])
                for p in pieces:  # shift past the header line
                    p["line_start"] += 1
                    p["line_end"] += 1
                entry["columns"] = lines[0].split(",")
                entry["n_rows"] = len(lines) - 1
            else:
                pieces = chunk_lines(lines, TEXT_CHUNK_CHARS)

        entry["n_chunks"] = len(pieces)
        manifest_files.append(entry)
        for n, p in enumerate(pieces, start=1):
            all_chunks.append({
                "chunk_id": f"CH-{len(all_chunks) + 1:04d}",
                "file": rel,
                "seq": n,
                "kind": entry["kind"],
                "source_type": entry["source_type"],
                "loc": f"lines {p['line_start']}-{p['line_end']}" if p["line_start"] else "image",
                **p,
            })

    inputs_hash = hashlib.sha256("".join(f"{e['file']}:{e['sha256']}" for e in manifest_files).encode()).hexdigest()
    manifest = {
        "run_id": run_id,
        "library": str(library),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs_hash": inputs_hash,
        "n_files": len(manifest_files),
        "n_chunks": len(all_chunks),
        "files": manifest_files,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    with (out_dir / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    with (out_dir / "run_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"run_id": run_id, "stage": "ingest", "ts": manifest["created"], "inputs_hash": inputs_hash,
                            "n_files": manifest["n_files"], "n_chunks": manifest["n_chunks"]}) + "\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A0 Ingestor: library -> chunks.jsonl + manifest.json")
    ap.add_argument("--library", default="library", type=Path)
    ap.add_argument("--runs-dir", default="runs", type=Path)
    ap.add_argument("--run-id", default=datetime.now().strftime("run_%Y%m%d_%H%M%S"))
    args = ap.parse_args(argv)
    manifest = ingest(args.library, args.runs_dir / args.run_id, args.run_id)
    print(f"run {manifest['run_id']}: {manifest['n_files']} files -> {manifest['n_chunks']} chunks")
    for e in manifest["files"]:
        print(f"  {e['source_type']:<22} {e['n_chunks']:>3}  {e['file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
