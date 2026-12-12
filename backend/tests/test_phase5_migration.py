from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.sandbox.docker_runner import RunResult


@pytest.fixture
def migration(monkeypatch, tmp_path):
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.db"))
    monkeypatch.delenv("MIGRATION_MAX_ATTEMPTS", raising=False)
    llm = Mock()
    reviewer = llm.with_structured_output.return_value
    reviewer.invoke.return_value = Mock(verdict="approve", critique="Looks good.")
    sandbox = Mock()
    sandbox.run_tests.return_value = RunResult("passed", "", 0, 1, 0)
    monkeypatch.setattr("app.agent.graph.get_llm", lambda: llm)
    monkeypatch.setattr("app.sandbox.verify.get_sandbox", lambda: sandbox)
    return TestClient(app), llm, reviewer, sandbox


def run(migration, candidates, code="var x = 1;", tests=None):
    client, llm, _, _ = migration
    llm.invoke.side_effect = [Mock(content=f"```javascript\n{text}\n```") for text in candidates]
    response = client.post("/migrate", json={"language": "javascript", "code": code, "tests": tests})
    assert response.status_code == 200, response.text
    return response.json()


def test_line_shift_alone_fixes_nothing(migration):
    candidate = "// moved\nvar x = 1;"
    result = run(migration, [candidate] * 3)
    assert (result["findings_before"], result["findings_after"], result["findings_fixed"]) == (1, 1, 0)
    assert result["remaining_findings"][0]["line"] == 2
    assert result["migration_status"] == "needs_review"
    assert result["attempt_count"] == 3


def test_partial_fix_and_new_pattern_are_counted_separately(migration):
    candidate = "const x = 1;\nvar y = 2;\nx == y;"
    result = run(migration, [candidate] * 3, "var x = 1; var y = 2;")
    assert result["findings_fixed"] == 1
    assert [entry["rule_id"] for entry in result["remaining_findings"]] == ["legacy-var"]
    assert [entry["rule_id"] for entry in result["introduced_findings"]] == ["loose-equality"]


def test_reviewer_never_approves_invalid_syntax(migration):
    result = run(migration, ["const x;"] * 3)
    assert (result["syntax_valid"], result["migration_status"], result["findings_fixed"]) == (False, "failed", 0)
    assert result["syntax_errors"]
    migration[2].invoke.assert_not_called()


def test_review_budget_exhaustion_is_needs_review(migration):
    migration[2].invoke.return_value = Mock(verdict="revise", critique="Changed behavior.")
    result = run(migration, ["const x = 1;"] * 3)
    assert result["reviewer_verdict"] == "revise"
    assert result["migration_status"] == "needs_review"
    assert (result["attempt_count"], result["repair_count"], result["llm_request_count"]) == (3, 2, 6)


def test_execution_failure_is_repaired_without_rewriting_tests(migration):
    sandbox = migration[3]
    sandbox.run_tests.side_effect = [RunResult("failed", "AssertionError: wrong value", 1, 1, 1),
                                     RunResult("passed", "", 0, 1, 0)]
    result = run(migration, ["let x = 2;", "let x = 1;"], tests="original test suite")
    assert (result["migration_status"], result["verified"], result["attempt_count"]) == ("completed", True, 2)
    assert [call.args[2] for call in sandbox.run_tests.call_args_list] == ["original test suite"] * 2
    repair_prompt = migration[1].invoke.call_args.args[0][-1].content
    assert "AssertionError: wrong value" in repair_prompt and "let x = 2;" in repair_prompt


def test_persistent_failure_respects_configured_shared_budget(migration, monkeypatch):
    monkeypatch.setenv("MIGRATION_MAX_ATTEMPTS", "2")
    migration[3].run_tests.return_value = RunResult("failed", "assertion", 1, 1, 1)
    result = run(migration, ["const x;", "let x = 2;"], tests="original tests")
    assert result["attempt_count"] == 2
    assert result["migration_status"] == "needs_review"
    assert result["verification"]["status"] == "failed"


def test_infrastructure_failure_does_not_trigger_repair(migration):
    migration[3].run_tests.return_value = RunResult("error", "Docker image missing.")
    result = run(migration, ["const x = 1;"], tests="original tests")
    assert (result["attempt_count"], result["repair_count"], result["migration_status"]) == (1, 0, "needs_review")
    assert result["verification"]["status"] == "error"


def test_clean_source_does_not_call_model(migration):
    result = run(migration, [], code="const x = 1;")
    assert (result["migration_status"], result["attempt_count"]) == ("no_changes", 0)
    migration[1].invoke.assert_not_called()


def test_valid_candidate_without_tests_is_unverified(migration):
    result = run(migration, ["const x = 1;"])
    assert result["migration_status"] == "completed"
    assert result["verification"]["status"] == "skipped"
    assert result["verified"] is False
    migration[3].run_tests.assert_not_called()


def test_provider_exception_text_is_not_returned(migration):
    migration[1].invoke.side_effect = RuntimeError("sensitive provider detail")
    response = migration[0].post("/migrate", json={"language": "javascript", "code": "var x = 1;"})
    assert response.status_code == 200
    assert response.json()["migration_status"] == "failed"
    assert "sensitive provider detail" not in response.text


def test_zero_executed_tests_cannot_verify(migration):
    migration[3].run_tests.return_value = RunResult("passed", "no tests", 0, 0, 0)
    result = run(migration, ["const x = 1;"], tests="original tests")
    assert result["verification"]["status"] == "error"
    assert result["verified"] is False
    assert result["attempt_count"] == 1


def test_keeps_better_earlier_candidate_for_manual_review(migration):
    migration[2].invoke.return_value = Mock(verdict="revise", critique="Review the behavior.")
    result = run(migration, ["const x = 2;", "const x;", "const x;"])
    assert result["final_code"] == "const x = 2;"
    assert result["selected_attempt"] == 1
    assert result["migration_status"] == "needs_review"


def test_changing_a_var_initializer_does_not_earn_modernization_credit(migration):
    result = run(migration, ["var x = 2;"] * 3)
    assert result["findings_fixed"] == 0
    assert result["remaining_findings"][0]["rule_id"] == "legacy-var"
    assert result["introduced_findings"] == []


def test_python_target_check_rejects_return_outside_function(migration):
    llm = migration[1]
    llm.invoke.return_value = Mock(content="return 1")
    response = migration[0].post("/migrate", json={"language": "python", "code": "print 'hello'"})
    assert response.status_code == 200
    data = response.json()
    assert data["findings_before"] == 1 and data["syntax_valid"] is False
    assert data["migration_status"] == "failed"
    assert "outside function" in data["syntax_errors"][0]


def test_partially_modernizing_a_grouped_var_declaration(migration):
    result = run(migration, ["const x = 1; var y = 2;"] * 3, "var x = 1, y = 2;")
    assert (result["findings_before"], result["findings_after"], result["findings_fixed"]) == (2, 1, 1)
