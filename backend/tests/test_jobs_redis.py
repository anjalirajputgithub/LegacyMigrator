"""Opt-in integration against an actual Redis server and separate RQ process."""

import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from app.main import app
from tests.test_jobs import request_for

pytestmark = pytest.mark.redis


def test_separate_rq_worker_delivers_job_after_api_restart(monkeypatch, tmp_path):
    url = os.getenv("TEST_JOB_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_JOB_REDIS_URL to an isolated real Redis database.")
    monkeypatch.setenv("JOB_REDIS_URL", url)
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    monkeypatch.setenv("REPOSITORY_DATA_DIR", str(tmp_path / "repositories"))
    monkeypatch.setenv("JOB_DATA_DIR", str(tmp_path / "jobs"))
    with TestClient(app) as api:
        result = api.post("/jobs", json=request_for(api))
        assert result.status_code == 202, result.text
        assert result.json()["status"] == "queued"
        job_id = result.json()["job_id"]

    worker = subprocess.run([sys.executable, "-m", "app.jobs.worker", "--burst"],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
    assert worker.returncode == 0, worker.stderr
    with TestClient(app) as api:
        status = api.get(f"/jobs/{job_id}").json()
        assert status["status"] == "completed", (status, worker.stderr)
        assert status["migration_status"] == "no_changes"
        assert status["verification_status"] == "skipped"
        events = api.get(f"/jobs/{job_id}/events").text
        for stage in ["analysis", "planning", "original_behavior", "final_verification", "artifacts"]:
            assert f'"stage":"{stage}"' in events
        report = api.get(f"/jobs/{job_id}/report").json()
        archive = api.get(f"/jobs/{job_id}/artifacts/{report['artifacts']['archive']}")
        assert archive.status_code == 200 and archive.content.startswith(b"PK")


def test_separate_rq_worker_acknowledges_running_cancel(monkeypatch, tmp_path):
    """Real Redis, RQ and HTTP. The Groq HTTP endpoint is controlled for this test."""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    url = os.getenv("TEST_JOB_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_JOB_REDIS_URL to an isolated real Redis database.")
    entered, release = Event(), Event()

    class ModelHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            entered.set()
            if not release.wait(20):
                self.send_error(503)
                return
            result = json.dumps({"id": "fixture", "object": "chat.completion", "created": 1, "model": "fixture-model",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "def divide(x, y):\n    return x // y"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

    model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    service = Thread(target=model.serve_forever, daemon=True)
    service.start()
    monkeypatch.setenv("JOB_REDIS_URL", url)
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    monkeypatch.setenv("REPOSITORY_DATA_DIR", str(tmp_path / "repositories"))
    monkeypatch.setenv("JOB_DATA_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "groq")
    monkeypatch.setenv("MIGRATION_AGENT_MODEL", "fixture-model")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_API_BASE", f"http://127.0.0.1:{model.server_port}/openai/v1")
    monkeypatch.setenv("CHARACTERIZATION_ENABLE_PYTHON2", "0")
    try:
        with TestClient(app) as api:
            analysis = api.post("/repositories/analyze", json={"files": [
                {"path": "app.py", "content": "def divide(x, y):\n    return x / y\n"}
            ]}).json()
            plan = api.post("/repositories/plan", json={"repository_id": analysis["repository_id"]}).json()
            job = api.post("/jobs", json={field: plan[field] for field in
                ("repository_id", "plan_id", "source_sha256")}).json()
            route = f"/jobs/{job['job_id']}"
            with subprocess.Popen([sys.executable, "-m", "app.jobs.worker", "--burst"],
                                  cwd=Path(__file__).resolve().parents[1],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as worker:
                try:
                    # A fresh worker imports the full migration stack before its first request.
                    assert entered.wait(60), (
                        "The RQ worker never reached the configured model endpoint. "
                        f"Last job state: {api.get(route).json()['status']}."
                    )
                    current = api.post(route + "/cancel").json()
                    assert current["status"] == "cancel_requested"
                    assert api.get(route).json()["status"] == "cancel_requested"
                    release.set()
                    output, _ = worker.communicate(timeout=20)
                    assert worker.returncode == 0, output
                finally:
                    release.set()
                    if worker.poll() is None:
                        worker.kill()
                        worker.wait(timeout=5)
            status = api.get(route).json()
            assert status["status"] == "cancelled", status
            assert status["migration_status"] is None
            assert api.get(route + "/report").status_code == 404
    finally:
        release.set()
        model.shutdown()
        model.server_close()
        service.join()
