"""
The /migrate route end to end, with the analyzer, agent and sandbox faked,
so this tests the wiring: verify -> record -> respond.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import migrate, metrics as metrics_route
from app.sandbox.docker_runner import RunResult
from unittest.mock import Mock

FINDING = {"line": 1, "rule_id": "legacy-var", "severity": "warning", "message": "use let", "snippet": "var x"}


class FakeSandbox:
    def __init__(self, result=None, boom=False):
        self.result, self.boom, self.calls = result, boom, []

    def run_tests(self, language, code, tests):
        self.calls.append((language, code, tests))
        if self.boom:
            raise RuntimeError("sandbox exploded")
        return self.result


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "m.db"))
    llm = Mock()
    llm.invoke.return_value = Mock(content="let x = 1;")
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="ok")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda: llm)
    monkeypatch.setenv("MIGRATION_MAX_ATTEMPTS", "1")

    app = FastAPI()
    app.include_router(migrate.router)
    app.include_router(metrics_route.router)
    client = TestClient(app)

    def use_sandbox(sb):
        monkeypatch.setattr("app.sandbox.verify.get_sandbox", lambda: sb)
        return sb

    return client, use_sandbox, monkeypatch


BODY = {"code": "var x = 1;", "language": "javascript", "tests": "some tests"}


def test_passing_tests_mark_the_migration_verified(env):
    client, use_sandbox, _ = env
    sb = use_sandbox(FakeSandbox(RunResult("passed", "ok", 0, tests_run=3, tests_failed=0, duration_s=1.0)))

    data = client.post("/migrate", json=BODY).json()

    assert data["verified"] is True
    assert data["verification"]["status"] == "verified"
    assert data["verification"]["tests_run"] == 3
    assert sb.calls == [("javascript", "let x = 1;", "some tests")]   # the MIGRATED code was tested


def test_failing_tests_are_not_verified_but_the_migration_is_still_returned(env):
    client, use_sandbox, _ = env
    use_sandbox(FakeSandbox(RunResult("failed", "boom", 1, tests_run=2, tests_failed=1)))

    resp = client.post("/migrate", json=BODY)

    assert resp.status_code == 200
    data = resp.json()
    assert data["verified"] is False
    assert data["verification"]["status"] == "failed"
    assert data["final_code"] == "let x = 1;"


def test_no_tests_means_skipped_and_no_sandbox_call(env):
    client, use_sandbox, _ = env
    sb = use_sandbox(FakeSandbox())

    data = client.post("/migrate", json={"code": "var x = 1;", "language": "javascript"}).json()

    assert data["verification"]["status"] == "skipped" and data["verified"] is False
    assert sb.calls == []


def test_sandbox_crash_still_returns_the_migration(env):
    client, use_sandbox, _ = env
    use_sandbox(FakeSandbox(boom=True))

    resp = client.post("/migrate", json=BODY)

    assert resp.status_code == 200
    assert resp.json()["verification"]["status"] == "error"
    assert resp.json()["final_code"] == "let x = 1;"


def test_clean_code_is_not_verified_or_recorded(env):
    client, use_sandbox, _ = env
    sb = use_sandbox(FakeSandbox())
    data = client.post("/migrate", json={**BODY, "code": "let x = 1;"}).json()

    assert data["verification"]["status"] == "skipped"
    assert sb.calls == []
    assert client.get("/metrics").json()["total_migrations"] == 0


def test_metrics_endpoint_reports_the_pass_rate(env):
    client, use_sandbox, _ = env
    for status in ("passed", "passed", "passed", "failed"):
        use_sandbox(FakeSandbox(RunResult(status, "", 0 if status == "passed" else 1, tests_run=1, tests_failed=0)))
        client.post("/migrate", json=BODY)
    use_sandbox(FakeSandbox())
    client.post("/migrate", json={"code": "var x = 1;", "language": "javascript"})   # skipped

    m = client.get("/metrics").json()

    assert m["total_migrations"] == 5
    assert m["verification_pass_rate"] == 0.75
    assert m["by_status"] == {"verified": 3, "failed": 1, "skipped": 1}
    assert m["first_attempt_approval_rate"] == 1.0
    assert m["by_language"]["javascript"]["total_migrations"] == 5