from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app.characterization.executor import Capture
from app.main import app
from tests.test_differential import reference_data, returned


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    monkeypatch.setenv("CHARACTERIZATION_DATA_DIR", str(tmp_path))
    executor = Mock()
    executor.run.side_effect = lambda runtime, code, inputs, timeout: Capture(
        "observed", returned("number", str(inputs.arguments[0])), 0,
    )
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    return TestClient(app), tmp_path


def test_compare_external_reference_provenance_and_reject_stale(api):
    client, _ = api
    source = "function f(x){return x;}"
    data = reference_data(source)
    body = {"language": "javascript", "original_code": source, "migrated_code": source,
            "dataset": data.model_dump(mode="json")}
    response = client.post("/verify/differential", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["provenance"] == "external_dataset"
    assert response.json()["status"] == "equivalent_on_tested_inputs"
    assert client.post("/verify/differential", json={**body, "original_code": source + " "}).status_code == 409
    assert client.get("/metrics").json()["differential"]["standalone"]["sessions"] == 1


def test_local_dataset_is_reused_and_evidence_separates_unit_tests(api, monkeypatch):
    client, path = api
    source = "function f(x){var y = x; return y;}"
    dataset_id = "a" * 32
    data = reference_data(source).model_copy(update={"dataset_id": dataset_id})
    (path / f"{dataset_id}.json").write_text(data.model_dump_json(), encoding="utf-8")
    llm = Mock()
    llm.invoke.return_value = Mock(content="function f(x){const y = x; return y;}")
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    response = client.post("/migrate", json={"language": "javascript", "code": source,
                           "differential_verification": {"characterization_id": dataset_id}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["differential"]["provenance"] == "local_dataset"
    assert body["verified"] and body["verification"]["status"] == "skipped"
    assert body["evidence"]["resolved_findings"][0]["rule_id"] == "legacy-var"
    assert body["evidence"]["source_sha256"] == data.source_sha256
    metrics = client.get("/metrics").json()["differential"]["migration"]
    assert metrics["sessions"] == 1 and metrics["verification_attempts"] == 1


def test_legacy_api_remains_opt_in(api):
    client, _ = api
    response = client.post("/migrate", json={"language": "python", "code": "x = 1"})
    assert response.status_code == 200 and response.json()["migration_status"] == "no_changes"
    assert response.json()["differential"] is None
