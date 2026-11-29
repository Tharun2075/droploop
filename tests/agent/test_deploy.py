"""deploy/ scripts: dry runs only, never Google Cloud."""
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))

import agent_engine  # noqa: E402


def _clean_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GOOGLE_", "DROPLOOP_", "CLOUDSDK_"))}
    env["DROPLOOP_STORE"] = "memory"
    return env


def test_agent_engine_dry_run_builds_adkapp_and_queues_offline():
    # Subprocess: AdkApp.set_up() writes GOOGLE_* env vars, keep them out of pytest.
    r = subprocess.run([sys.executable, "deploy/agent_engine.py", "--dry-run"], cwd=ROOT,
                       env=_clean_env(), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    out = r.stdout
    assert "local AdkApp built: agent=droploop_closeout" in out
    assert 'call post_cash({"order_id": "O-101", "amount_inr": 1500})' in out
    assert "result queued_id=Q-" in out  # verifier gate queued the off-amount cash
    assert "dry run OK: nothing was sent to Google Cloud" in out
    assert '"DROPLOOP_STORE": "firestore"' in out  # shared store is the default


def test_agent_engine_config_shares_store():
    # In-memory store is one per instance: the verifier's next turn saw an empty queue.
    cfg = agent_engine.deploy_config("gs://b", "n", "d")
    assert cfg["env_vars"]["DROPLOOP_STORE"] == "firestore"
    mem = agent_engine.deploy_config("gs://b", "n", "d", store="memory")
    assert mem["env_vars"]["DROPLOOP_STORE"] == "memory"


def test_agent_engine_main_defaults_to_firestore(monkeypatch):
    seen = []
    real = agent_engine.deploy_config
    monkeypatch.setattr(agent_engine, "deploy_config",
                        lambda *a, **k: seen.append((a, k)) or real(*a, **k))
    assert agent_engine.main(["--project", "p", "--bucket", "gs://b"]) == 0
    (args, kw), = seen
    assert kw.get("store", args[3] if len(args) > 3 else None) == "firestore"


def test_agent_engine_config_avoids_reserved_env_vars():
    cfg = agent_engine.deploy_config("gs://b", "n", "d")
    assert not set(cfg["env_vars"]) & agent_engine.RESERVED_ENV
    assert not any(k.startswith("GOOGLE_CLOUD_AGENT_ENGINE") for k in cfg["env_vars"])
    assert cfg["extra_packages"] == ["droploop"] and cfg["staging_bucket"] == "gs://b"


def test_agent_engine_without_yes_deploy_only_plans(capsys):
    assert agent_engine.main(["--project", "p"]) == 0
    out = capsys.readouterr().out
    assert "plan only" in out and "gs://p-agent-staging" in out


def test_cloud_run_dry_run_prints_websocket_and_secret_flags():
    r = subprocess.run(["bash", "deploy/cloud_run.sh", "--dry-run", "--project", "demo-p"],
                       cwd=ROOT, env=_clean_env(), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    deploy = next(line for line in r.stdout.splitlines() if " run deploy " in line)
    for flag in ("--region=asia-south1", "--timeout=3600", "--session-affinity",
                 "--max-instances=1", "--set-secrets=GEMINI_API_KEY=gemini-api-key:latest",
                 "--source=.", "--project=demo-p"):
        assert flag in deploy, flag
    # the key is never an env literal
    assert "GEMINI_API_KEY" not in deploy.split("--set-env-vars=")[1].split()[0]
    assert "DROPLOOP_DISPATCH_TOKEN=dispatch-token:latest" in deploy
    assert "--account=" not in deploy  # no account baked in; DROPLOOP_GCP_ACCOUNT sets it
    env = {**_clean_env(), "DROPLOOP_GCP_ACCOUNT": "ops@example.com",
           "DROPLOOP_KEY_VERSION": "3", "DROPLOOP_TOKEN_VERSION": "2"}
    r = subprocess.run(["bash", "deploy/cloud_run.sh", "--dry-run", "--project", "demo-p"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    deploy = next(line for line in r.stdout.splitlines() if " run deploy " in line)
    assert "--account=ops@example.com" in deploy
    assert "GEMINI_API_KEY=gemini-api-key:3,DROPLOOP_DISPATCH_TOKEN=dispatch-token:2" in deploy
    assert r.stdout.count("secretmanager.secretAccessor") == 2


def test_cloud_run_script_parses():
    assert subprocess.run(["bash", "-n", "deploy/cloud_run.sh"], cwd=ROOT).returncode == 0


def test_register_gemini_enterprise_dry_run(capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("reg", ROOT / "deploy" / "register_gemini_enterprise.py")
    reg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reg)
    eng = "projects/123/locations/asia-south1/reasoningEngines/456"
    assert reg.main(["--project", "p", "--app-id", "app1", "--engine", eng, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert ("https://global-discoveryengine.googleapis.com/v1alpha/projects/p/locations/global/"
            "collections/default_collection/engines/app1/assistants/default_assistant/agents") in out
    assert f'"reasoningEngine": "{eng}"' in out and "dry run: nothing sent" in out
    assert "licence" in out
    req = reg.register_request("p", "a", eng, "eu")
    assert req["url"].startswith("https://eu-discoveryengine.googleapis.com/")
    import pytest
    with pytest.raises(ValueError):
        reg.register_request("p", "a", "reasoningEngines/456")


def test_a2a_agent_card(monkeypatch):
    import pytest
    pytest.importorskip("a2a", reason="needs --extra a2a")
    from starlette.testclient import TestClient

    from deploy.a2a_app import app
    with TestClient(app) as c:
        r = c.get("/.well-known/agent-card.json")
        rpc = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {}}
        assert c.post("/", json=rpc).status_code == 401
        assert c.post("/", json=rpc, headers={"Authorization": "Bearer wrong"}).status_code == 401
        monkeypatch.setenv("A2A_TOKEN", "t0k")
        assert c.post("/", json={"jsonrpc": "2.0", "id": 1, "method": "nope"},
                      headers={"Authorization": "Bearer t0k"}).status_code != 401
    assert r.status_code == 200
    card = r.json()
    assert card["name"] == "droploop_closeout"
    assert card["supportedInterfaces"][0]["url"] == "http://localhost:8001"
    assert "post_cash" in [s["name"] for s in card["skills"]]
