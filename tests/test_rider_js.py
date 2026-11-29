"""Tool chip text in web/rider.js: a read tool (lookup_order) says checked, never saved."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "web" / "rider.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def tag(name: str, result: dict) -> str:
    src = JS.read_text()
    fn = re.search(r"^function toolTag\(.*$", src, re.M).group(0)
    tools = re.search(r"^const READ_TOOLS = .*$", src, re.M).group(0)
    js = f"{tools}\n{fn}\nprocess.stdout.write(toolTag({json.dumps(name)}, {json.dumps(result)}));"
    return subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout


def test_lookup_says_checked_not_saved():
    assert tag("lookup_order", {"ok": True, "order_id": "O-101"}) == " - checked"


def test_write_tools_keep_saved_queued_failed():
    assert tag("mark_delivered", {"ok": True, "write_id": "W-1"}) == " - saved"
    assert tag("post_cash", {"ok": True, "queued_id": "Q-1"}) == " - waiting for dispatcher"
    assert tag("lookup_order", {"ok": False, "reason": "2 matches"}) == " - 2 matches"
