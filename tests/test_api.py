import os
os.environ.setdefault("BASH_MCP_PROJECTS_ROOT", "/tmp/owui-bash-test-root")

from fastapi.testclient import TestClient
from app import app, PROJECTS_ROOT

PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
client = TestClient(app)


def test_echo_succeeds():
    r = client.post("/run_bash", json={"command": "echo hi"})
    assert r.status_code == 200
    body = r.json()
    assert body["stdout"].strip() == "hi"
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_nonzero_exit():
    r = client.post("/run_bash", json={"command": "false"})
    assert r.json()["exit_code"] == 1


def test_timeout():
    r = client.post("/run_bash", json={"command": "sleep 5", "timeout": 1})
    body = r.json()
    assert body["timed_out"] is True
    assert body["exit_code"] == 124


def test_state_persists_across_calls():
    client.post("/run_bash", json={"command": "echo persisted > marker.txt"})
    r = client.post("/run_bash", json={"command": "cat marker.txt"})
    assert r.json()["stdout"].strip() == "persisted"


def test_bad_cwd_returns_400():
    r = client.post("/run_bash", json={"command": "echo hi", "cwd": "../../etc"})
    assert r.status_code == 400


def test_timeout_preserves_pre_timeout_output():
    r = client.post(
        "/run_bash", json={"command": "echo EARLYOUTPUT; sleep 5", "timeout": 1}
    )
    body = r.json()
    assert body["timed_out"] is True
    assert "EARLYOUTPUT" in body["stdout"]


def test_signal_death_exit_code():
    # bash kills itself with SIGKILL (9) → conventional 128+9 = 137, not -9.
    r = client.post("/run_bash", json={"command": "kill -9 $$"})
    assert r.json()["exit_code"] == 137


def test_large_output_is_truncated_not_unbounded():
    # Emit well over MAX_OUTPUT; response must come back truncated and bounded.
    r = client.post(
        "/run_bash",
        json={"command": "yes ABCDEFGH | head -c 500000", "timeout": 30},
    )
    body = r.json()
    assert body["truncated"] is True
    assert len(body["stdout"].encode("utf-8")) <= 100000
