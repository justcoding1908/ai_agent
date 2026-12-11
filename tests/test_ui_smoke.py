"""The Streamlit app renders without errors and shows both gates (read-only: it clicks nothing)."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not any((ROOT / "runs").glob("*/chunks.jsonl")), reason="no run to display")


def test_app_renders_gate_tabs_and_state():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=60).run()
    assert not at.exception
    main = ["Overview", "H1: results + exposure", "H2: pack + export", "Outputs", "Trace a claim", "Refused + conflicts", "Audit trail"]
    assert [t.label for t in at.tabs if t.label in main] == main                                  # (reader tabs nest inside Outputs)
    assert any("State:" in m.value for m in at.sidebar.markdown)
    export = [b for b in at.button if b.label == "Export to outbox/"]
    assert not export or export[0].proto.disabled or "approved" in at.sidebar.markdown[0].value.lower()   # locked unless both gates approved
