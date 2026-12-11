"""A0 ingest: chunking, content-based classification and image metadata. Uses synthetic files only."""
import json

from PIL import Image

from engine.ingest import chunk_lines, classify, ingest, load_rules


def test_classification_uses_content_not_filename(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    # misleading names on purpose
    (lib / "notes_final.txt").write_text(
        "**From:** A <a@x.example>\n**To:** B\n**Date:** Mon\n**Subject:** hello\n\nbody\n", encoding="utf-8")
    (lib / "readme.md").write_text(
        "# Agreement\nThis master services agreement covers confidential information.\n"
        "14.1 The Vendor shall not disclose.\n14.2 Terms survive termination.\n15.1 Publicity needs approval.\n",
        encoding="utf-8")
    m = ingest(lib, tmp_path / "run", "t")
    types = {e["file"]: e["source_type"] for e in m["files"]}
    assert types["notes_final.txt"] == "email_thread"
    assert types["readme.md"] == "contract_clause"


def test_chunks_are_numbered_and_cover_every_line():
    lines = [f"line {i}" if i % 5 else "" for i in range(1, 101)]
    chunks = chunk_lines(lines, max_chars=60)
    assert chunks[0]["line_start"] == 1 and chunks[-1]["line_end"] == 100
    for a, b in zip(chunks, chunks[1:]):
        assert b["line_start"] == a["line_end"] + 1


def test_table_chunks_repeat_header_and_keep_file_line_numbers(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    rows = "\n".join(f"{i},{i * 2}" for i in range(1, 801))
    (lib / "t.csv").write_text("a,b\n" + rows + "\n", encoding="utf-8")
    m = ingest(lib, tmp_path / "run", "t")
    chunks = [json.loads(l) for l in (tmp_path / "run" / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert m["files"][0]["n_rows"] == 800 and len(chunks) > 1
    assert all(c["text"].startswith("a,b\n") for c in chunks)
    assert chunks[0]["line_start"] == 2 and chunks[-1]["line_end"] == 801


def test_image_exif_gps_is_read(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    img = Image.new("RGB", (20, 10))
    exif = Image.Exif()
    exif[0x010F] = "CamMaker"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (21.0, 50.0, 0.0), "E", (82.0, 3.0, 0.0)
    img.save(lib / "p.jpg", exif=exif)
    m = ingest(lib, tmp_path / "run", "t")
    chunk = json.loads((tmp_path / "run" / "chunks.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert m["files"][0]["source_type"] == "image" and m["files"][0]["needs_caption"]
    assert chunk["meta"]["has_gps"] and abs(chunk["meta"]["exif_gps_decimal"]["lat"] - 21.83333) < 1e-3


def test_rules_load_and_unknown_text_falls_back(tmp_path):
    t, _ = classify("just some words", ".txt", load_rules())
    assert t == "document"
