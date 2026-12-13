from unittest.mock import Mock

from app.agent.graph import run_migration
from app.characterization.executor import Capture
from app.differential.models import Settings
from app.differential.reference import prepare_reference
from tests.test_differential import reference_data, returned

SOURCE = "def f(x):\n return x / 2"
INCORRECT = "def f(x):\n return x / 2"
CORRECTED = "def f(x):\n return x // 2 if isinstance(x, int) else x / 2"


def test_verified_differential_repair_preserves_case_arguments(monkeypatch):
    data = reference_data(SOURCE, "python", [(5, "captured", returned("int", "2"))])
    reference = prepare_reference(data, data.source_sha256, "python", "captured", Settings())
    llm = Mock()
    llm.invoke.side_effect = [Mock(content=INCORRECT), Mock(content=CORRECTED)]
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    executor = Mock()
    executor.run.side_effect = lambda runtime, code, row, deadline: Capture(
        "observed", returned("int", "2") if code == CORRECTED else returned("float", "2.5"), 0,
    )
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    unit_verifier = Mock(return_value={"status": "verified", "tests_run": 1, "tests_failed": 0,
                                       "output": "", "duration_s": 0.1})
    monkeypatch.setattr("app.agent.graph.verify_migration", unit_verifier)
    result = run_migration(SOURCE, "python", [], tests="original user tests", reference=reference)
    assert [call.args[2] for call in unit_verifier.call_args_list] == ["original user tests"] * 2
    assert result["migration_status"] == "completed" and result["attempt_count"] == 2
    assert result["differential"].status == "equivalent_on_tested_inputs"
    assert len(executor.run.call_args_list) == 4
    assert all(call.args[2].arguments == (5,) for call in executor.run.call_args_list)
    repair_prompt = llm.invoke.call_args.args[0][-1].content
    assert "return_value_and_type_mismatch" in repair_prompt and "2.5" in repair_prompt


def test_shared_global_budget_stops_persistent_regressions(monkeypatch):
    data = reference_data(SOURCE, "python", [(5, "captured", returned("int", "2"))])
    settings = Settings(max_llm_calls=4, max_attempts=8)
    reference = prepare_reference(data, data.source_sha256, "python", "captured", settings)
    llm = Mock()
    llm.invoke.return_value = Mock(content=INCORRECT)
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    executor = Mock()
    executor.run.return_value = Capture("observed", returned("float", "2.5"), 0)
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    result = run_migration(SOURCE, "python", [], reference=reference)
    assert (result["attempt_count"], result["llm_request_count"]) == (2, 4)
    assert result["migration_status"] == "needs_review"
    assert result["differential"].mismatched_cases == 1
    assert result["repair_history"][1].repair_trigger == "differential"


def test_infrastructure_failure_does_not_repair(monkeypatch):
    data = reference_data(SOURCE, "python", [(5, "captured", returned("int", "2"))])
    reference = prepare_reference(data, data.source_sha256, "python", "captured", Settings())
    llm = Mock()
    llm.invoke.return_value = Mock(content=INCORRECT)
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    executor = Mock()
    executor.run.return_value = Capture("infrastructure_error")
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    result = run_migration(SOURCE, "python", [], reference=reference)
    assert result["attempt_count"] == 1
    assert result["migration_status"] == "needs_review"
    assert result["differential"].mismatched_cases == 0


def test_stop_on_holdout_without_including_its_results_in_any_prompt(monkeypatch):
    data = reference_data()
    reference = prepare_reference(data, data.source_sha256, "javascript", "captured", Settings())
    held_arguments = {case.arguments for case in data.cases if case.id in reference.holdout_ids}
    llm = Mock()
    llm.invoke.return_value = Mock(content="function f(x){ return x; }")
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    executor = Mock()
    executor.run.side_effect = lambda runtime, code, row, timeout: Capture(
        "observed", returned("string", "HELD_OUT_SECRET") if row.arguments in held_arguments else
        returned("number", str(row.arguments[0])), 0,
    )
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    result = run_migration("function f(x){return x;}", "javascript", [], reference=reference)
    assert result["differential"].holdout.status == "failed" and result["attempt_count"] == 1
    assert "HELD_OUT_SECRET" not in str(llm.mock_calls)
    assert result["migration_status"] == "needs_review"
