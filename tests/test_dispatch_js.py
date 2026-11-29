"""Recent Writes text in web/dispatch.js: a created record must never render as [object Object]."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "web" / "dispatch.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def write_text(entry: dict) -> str:
    src = f"const {{ writeText }} = require({json.dumps(str(JS))}); process.stdout.write(writeText({json.dumps(entry)}));"
    return subprocess.run(["node", "-e", src], capture_output=True, text=True, check=True).stdout


def test_created_slot_reads_as_reattempt():
    out = write_text({"write_id": "W-9", "record_path": "slots/S-000006", "field": "*", "kind": "create", "before": None,
                      "after": {"slot_id": "S-000006", "order_id": "O-104", "rider_id": "R-7", "slot": "2026-11-30T18:00"}})
    assert out == "reattempt O-104 → 2026-11-30 18:00 (create)"
    assert "[object Object]" not in out


def test_other_create_lists_fields_and_set_unchanged():
    out = write_text({"record_path": "notes/N-1", "field": "*", "kind": "create", "before": None, "after": {"text": "hi"}})
    assert out == "N-1 created: text=hi (create)"
    out = write_text({"record_path": "orders/O-103", "field": "cash_inr", "kind": "set", "before": None, "after": 560})
    assert out == "O-103 cash_inr:  → 560"
