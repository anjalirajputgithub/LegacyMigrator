from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.characterization.executor import Capture
from app.characterization.models import Observation, TaggedValue


@pytest.fixture
def app_client(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERIZATION_DATA_DIR", str(tmp_path / "datasets"))
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.db"))
    return TestClient(app)


BODY = {"language": "javascript", "code": "function f(x){return x;}", "max_total_cases": 1}


def test_api_only_accepts_supported_languages_and_bounded_limits(app_client):
    assert app_client.post("/characterize", json={**BODY, "language": "ruby"}).status_code == 422
    assert app_client.post("/characterize", json={**BODY, "max_total_cases": 10000}).status_code == 422
    assert app_client.post("/characterize", json={**BODY, "source_sha256": "0" * 64}).status_code == 409


def test_captures_a_runtime_observation_and_updates_separate_metrics(app_client, monkeypatch):
    executor = Mock()
    executor.run.return_value = Capture(
        "observed", Observation(kind="returned", result=TaggedValue(type="number", value="9"), stdout="observed"),
        exit_code=0, duration_s=0.02,
    )
    monkeypatch.setattr("app.characterization.service.DockerExecutor", lambda: executor)
    response = app_client.post("/characterize", json=BODY)
    assert response.status_code == 200
    data = response.json()
    assert data["coverage"] == "unavailable" and data["status"] == "completed"
    assert data["cases"][0]["expected"]["result"]["value"] == "9"
    assert data["cases"][0]["executions"] == 2 and executor.run.call_count == 2
    assert all(call.args[1] == BODY["code"] for call in executor.run.call_args_list)
    metrics = app_client.get("/metrics").json()
    assert metrics["total_migrations"] == 0 and metrics["characterization"]["captured_cases"] == 1


def test_migration_accepts_opt_in_without_passing_dataset_to_agent(app_client, monkeypatch):
    executor = Mock()
    executor.run.return_value = Capture("infrastructure_error", detail="No Docker image.")
    monkeypatch.setattr("app.characterization.service.DockerExecutor", lambda: executor)
    migration = Mock(return_value={"final_code": "const x = 1;", "explanation": "Completed.",
                                   "findings_fixed": 1, "revisions": 1, "migration_status": "completed",
                                   "verification": {"status": "skipped"}})
    monkeypatch.setattr("app.api.routes.migrate.run_migration", migration)
    source = "function f(){var x = 1; return x;}"
    response = app_client.post("/migrate", json={
        "code": source, "language": "javascript", "characterization": {"max_total_cases": 1},
    })
    assert response.status_code == 200
    result = response.json()
    assert result["migration_status"] == "completed"
    assert result["characterization"]["status"] == "error"
    assert migration.call_args.kwargs == {"repo_id": None, "tests": None}
    assert executor.run.call_count == 1
    assert app_client.post("/migrate", json=BODY).json()["characterization"] is None


def test_optional_model_supplies_arguments_only(app_client, monkeypatch):
    provider = Mock()
    provider.with_structured_output.return_value.invoke.return_value = {"arguments": [["case from model"]]}
    executor = Mock()
    executor.run.return_value = Capture("observed", Observation(
        kind="returned", result=TaggedValue(type="number", value="7"), stdout="",
    ))
    monkeypatch.setattr("app.characterization.service.get_llm", Mock(return_value=provider))
    monkeypatch.setattr("app.characterization.service.DockerExecutor", lambda: executor)
    result = app_client.post("/characterize", json={**BODY, "llm_assisted": True, "max_total_cases": 3}).json()
    assisted = next(case for case in result["cases"] if case["strategy"] == "llm")
    assert assisted["arguments"] == ["case from model"]
    assert assisted["expected"]["result"]["value"] == "7"
    assert result["llm_input_requests"] == 1
