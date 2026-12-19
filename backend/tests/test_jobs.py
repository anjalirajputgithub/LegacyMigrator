"""The durable job contract uses a fake transport in the ordinary suite."""

from fastapi.testclient import TestClient
import pytest

from app.main import app


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    monkeypatch.setenv("REPOSITORY_DATA_DIR", str(tmp_path / "repositories"))
    monkeypatch.setenv("JOB_DATA_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr("app.jobs.queue.dispatch", lambda *args, **kwargs: None)
    with TestClient(app) as session:
        yield session


def request_for(client):
    analysis = client.post("/repositories/analyze", json={"files": [
        {"path": "app.py", "content": "def identity(x):\n    return x\n"}
    ]}).json()
    plan = client.post("/repositories/plan", json={"repository_id": analysis["repository_id"]}).json()
    return {field: plan[field] for field in ("repository_id", "plan_id", "source_sha256")}


def test_jobs_submit_idempotently_cancel_and_replay(client):
    request = request_for(client)
    headers = {"Idempotency-Key": "same-run"}
    first = client.post("/jobs", json=request, headers=headers)
    assert first.status_code == 202, first.text
    job = first.json()
    assert job["status"] == "queued"
    assert client.post("/jobs", json=request, headers=headers).json()["job_id"] == job["job_id"]
    assert client.post("/jobs", json={**request, "options": {"max_files": 1}},
                       headers=headers).status_code == 409
    url = "/jobs/" + job["job_id"]
    assert client.post(url + "/cancel").json()["status"] == "cancelled"
    assert client.get(url).json()["status"] == "cancelled"
    assert client.get("/jobs").json()[0]["job_id"] == job["job_id"]
    assert client.get("/jobs", params={"status": "cancelled"}).json()[0]["job_id"] == job["job_id"]
    assert client.get("/jobs", params={"status": "running"}).json() == []
    assert client.get(url + "/report").status_code == 404
    events = client.get(url + "/events").text
    assert "id: " in events and '"state":"queued"' in events and '"state":"cancelled"' in events
    first_event = next(line.split(" ", 1)[1] for line in events.splitlines() if line.startswith("id: "))
    resumed = client.get(url + "/events", headers={"Last-Event-ID": first_event}).text
    assert '"state":"queued"' not in resumed and '"state":"cancelled"' in resumed


def test_job_execution_publishes_job_scoped_artifacts(client):
    from app.jobs.worker import execute

    job = client.post("/jobs", json=request_for(client)).json()
    execute(job["job_id"])
    execute(job["job_id"])
    url = "/jobs/" + job["job_id"]
    current = client.get(url).json()
    assert current["status"] == "completed"
    assert current["migration_status"] == "no_changes"
    report = client.get(url + "/report").json()
    assert client.get(url + "/artifacts/" + report["artifacts"]["archive"]).content.startswith(b"PK")
    assert client.get(url + "/artifacts/" + "a" * 32).status_code == 404
    assert client.get("/metrics").json()["repository"]["attempts"] == 1


def test_queue_limit_and_job_storage_are_enforced(client, monkeypatch):
    monkeypatch.setenv("JOB_MAX_QUEUED", "1")
    request = request_for(client)
    assert client.post("/jobs", json=request).status_code == 202
    assert client.post("/jobs", json=request).status_code == 429


def test_running_cancellation_waits_for_worker_cleanup(client, monkeypatch):
    import sys
    from threading import Event, Thread

    from app.jobs.worker import execute
    from app.sandbox import docker_runner as docker

    entered = Event()
    release = Event()
    removed = []
    native_capture = docker._capture

    def capture(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return native_capture([sys.executable, "-c", "import time; time.sleep(30)"], b"", 30)

    def migrate(*args):
        docker.DockerSandbox()._run("test", "test", {})
        pytest.fail("Cancelled sandbox execution continued.")

    monkeypatch.setattr(docker, "docker_resource_error", lambda **kwargs: None)
    monkeypatch.setattr(docker, "_capture", capture)
    monkeypatch.setattr(docker.DockerSandbox, "_remove", staticmethod(lambda name: not removed.append(name)))
    monkeypatch.setattr("app.jobs.worker.migrate_snapshot", migrate)

    job_id = client.post("/jobs", json=request_for(client)).json()["job_id"]
    url = "/jobs/" + job_id
    worker = Thread(target=execute, args=(job_id,))
    worker.start()
    try:
        assert entered.wait(5)
        assert client.post(url + "/cancel").json()["status"] == "cancel_requested"
        assert client.get(url).json()["status"] == "cancel_requested"
    finally:
        release.set()
        worker.join(8)
    assert not worker.is_alive()
    assert len(removed) == 1 and removed[0].startswith("legacy-sandbox-")
    assert client.get(url).json()["status"] == "cancelled"
    assert client.get(url + "/report").status_code == 404


def test_interrupted_worker_is_reconciled_without_reexecution(client, monkeypatch):
    from app.jobs import store, worker

    job_id = client.post("/jobs", json=request_for(client)).json()["job_id"]
    assert store.claim(job_id)
    name = "legacy-sandbox-123456789abc"
    store.container(job_id, name)
    with store.transaction(write=True) as conn:
        conn.execute("UPDATE repository_jobs SET lease=0 WHERE id=?", (job_id,))
    cleaned = []
    monkeypatch.setattr(worker.DockerSandbox, "_remove", staticmethod(lambda name: not cleaned.append(name)))
    worker.recover()
    assert cleaned == [name]
    job = client.get("/jobs/" + job_id).json()
    assert job["status"] == "failed"
    assert "worker stopped" in job["error"]
    assert store.claim(job_id) is None


def test_redis_delivery_retries_are_bounded(monkeypatch, tmp_path):
    from redis.exceptions import ConnectionError
    from app.jobs import queue, store

    class RedisUnavailable:
        def fetch_job(self, job_id):
            raise ConnectionError

    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    monkeypatch.setenv("REPOSITORY_DATA_DIR", str(tmp_path / "repositories"))
    monkeypatch.setenv("JOB_DATA_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(queue, "get_queue", RedisUnavailable)
    with TestClient(app) as session:
        job_id = session.post("/jobs", json=request_for(session)).json()["job_id"]
        for _ in range(store.DISPATCH_RETRIES - 1):
            with store.transaction(write=True) as conn:
                conn.execute("UPDATE repository_jobs SET dispatch_at=0 WHERE id=?", (job_id,))
            queue.dispatch(job_id)
        status = session.get("/jobs/" + job_id).json()
        assert status["status"] == "failed"
        assert "bounded retries" in status["error"]


def test_legacy_local_provider_job_cannot_switch_to_groq(client, monkeypatch):
    import json

    from app.jobs import store, worker

    monkeypatch.setenv("MIGRATION_LLM_PROVIDER", "groq")
    job_id = client.post("/jobs", json=request_for(client)).json()["job_id"]
    with store.transaction(write=True) as conn:
        conn.execute("UPDATE repository_jobs SET provider=? WHERE id=?", (
            json.dumps({"name": "ollama", "model": "old-model", "base_url": "http://127.0.0.1:11434"}), job_id,
        ))
    monkeypatch.setattr(worker, "migrate_snapshot", lambda *args: pytest.fail("Job changed providers."))
    worker.execute(job_id)
    job = client.get("/jobs/" + job_id).json()
    assert job["status"] == "failed" and job["provider"] == "ollama"
    assert "provider configuration differs" in job["error"]


def test_snapshot_read_errors_retry_only_before_pipeline(client, monkeypatch):
    from app.jobs import worker

    def unavailable(*args):
        raise OSError("temporary")

    monkeypatch.setattr(worker, "load_snapshot_at", unavailable)
    job_id = client.post("/jobs", json=request_for(client)).json()["job_id"]
    route = "/jobs/" + job_id
    worker.execute(job_id)
    assert client.get(route).json()["stage"] == "snapshot_retry"
    worker.execute(job_id)
    assert client.get(route).json()["status"] == "queued"
    worker.execute(job_id)
    assert client.get(route).json()["status"] == "failed"


def test_sandbox_slot_is_shared_between_runner_instances(tmp_path, monkeypatch):
    from app.sandbox.docker_runner import DockerSandbox

    monkeypatch.setenv("SANDBOX_LOCK_DIR", str(tmp_path))
    first = DockerSandbox(max_concurrent=1)
    second = DockerSandbox(max_concurrent=1)
    slot = first._acquire_slot(lambda: 1)
    try:
        from time import monotonic
        deadline = monotonic() + 0.08
        assert second._acquire_slot(lambda: deadline - monotonic()) is None
    finally:
        slot.release()
    next_slot = second._acquire_slot(lambda: 1)
    assert next_slot is not None
    next_slot.release()
