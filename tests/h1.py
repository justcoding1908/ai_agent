"""Test helper: give a temporary run folder a real, valid H1 approval (the writing stages refuse to run without one)."""
from pathlib import Path

from engine import gates


def approve_h1(run_dir: Path, approver: str = "Test Delivery Lead") -> dict:
    for rel in gates.gate_config()["h1_files"]:
        path = run_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(f"# {path.stem}\n", encoding="utf-8")
    return gates.record_decision(run_dir, "H1", "approve", approver, "test fixture")
