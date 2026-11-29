"""The Cloud Run image installs requirements.txt only; the default store must import there."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_cloud_run_image_has_the_default_store_library():
    sh = (ROOT / "deploy/cloud_run.sh").read_text()
    store = re.search(r'STORE="\$\{DROPLOOP_STORE:-(\w+)\}"', sh).group(1)
    reqs = (ROOT / "requirements.txt").read_text()
    if store == "firestore":
        # revision 00005 served 500 on /api/state: No module named 'google.cloud'
        assert "google-cloud-firestore" in reqs
