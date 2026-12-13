"""Offline contracts for the live demo's private graph integration."""

import json
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app.agent.graph import finalize_node, run_migration
from app.agent.state import Candidate
from app.analyzer.validation import Validation
from app.characterization.executor import Capture
from app.differential.models import Settings
from app.differential.reference import prepare_reference
from app.main import app
from tests.test_differential import reference_data, returned

SOURCE = "def f(x):\n return x / 2"
SEED = "def f(x):\n return x / 2"
REPAIR = "def f(x):\n return x // 2"


def reference(settings=None, *, language="python", source=SOURCE, rows=None):
    data = reference_data(source, language, rows or [(5, "captured", returned("int", "2"))])
    return prepare_reference(data, data.source_sha256, language, "captured", settings or Settings())


def test_controlled_proposal_skips_only_its_review_and_repairs_with_real_graph(monkeypatch):
    ref = reference(Settings(max_sandbox_s=10))
    oracle = ref.dataset.model_dump_json()
    model = Mock()
    model.invoke.return_value.content = REPAIR
    reviewer = model.with_structured_output.return_value
    reviewer.invoke.return_value = Mock(verdict="approve", critique="Evidence checked.")
    factory = Mock(return_value=model)
    monkeypatch.setattr("app.agent.graph.get_llm", factory)
    executor = Mock()
    executor.run.side_effect = lambda runtime, code, row, timeout: Capture(
        "observed", returned("int", "2") if code == REPAIR else returned("float", "2.5"), 0,
    )
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    from app.differential.service import verify_candidate

    verify = Mock(wraps=verify_candidate)
    monkeypatch.setattr("app.agent.graph.verify_candidate", verify)
    observed = []
    result = run_migration(SOURCE, "python", [], reference=ref, initial_candidate=SEED,
                           on_attempt=observed.append)
    assert result["migration_status"] == "completed" and result["final_code"] == REPAIR
    assert result["llm_request_count"] == 2 and result["repair_count"] == 1
    assert model.invoke.call_count == reviewer.invoke.call_count == 1
    assert [attempt.history.proposal_origin for attempt in observed] == ["controlled_seed", "llm"]
    assert [attempt.differential.status for attempt in observed] == ["regression_detected", "equivalent_on_tested_inputs"]
    assert observed[0].history.reviewer_verdict is None
    assert all(0 < call.kwargs["timeout"] <= 10 for call in factory.call_args_list)
    assert verify.call_count == 2
    assert len({call.kwargs["deadline"] for call in verify.call_args_list}) == 1
    prompt = json.loads(model.invoke.call_args.args[0][-1].content)
    assert prompt["original_source"] == SOURCE and prompt["previous_candidate"] == SEED
    assert prompt["differential_counterexamples"][0]["expected"]["result"]["value"] == "2"
    assert prompt["differential_counterexamples"][0]["actual"]["result"]["value"] == "2.5"
    assert ref.dataset.model_dump_json() == oracle
    assert len(executor.run.call_args_list) == 4


def test_an_approved_candidate_without_required_differential_cannot_complete():
    candidate = Candidate(REPAIR, 1, validation=Validation(0, 0, 0, [], [], True, []), verdict="approve")
    state = {"best": candidate, "candidate": candidate, "source_code": SOURCE,
             "reference": reference(), "attempt_count": 1, "llm_request_count": 2}
    result = finalize_node(state)
    assert result["migration_status"] == "needs_review"
    assert "differential" in result["failure_reason"].lower()


def test_initial_candidate_cannot_be_set_in_production_api(monkeypatch, tmp_path):
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    response = TestClient(app).post("/migrate", json={
        "language": "python", "code": "x = 1", "initial_candidate": "raise Exception('injected')",
    })
    assert response.status_code == 200
    assert response.json()["final_code"] == "x = 1"
    schema = TestClient(app).get("/openapi.json").json()
    assert "initial_candidate" not in schema["components"]["schemas"]["MigrateRequest"]["properties"]


def test_python_candidate_iterator_is_type_only_and_never_an_oracle():
    import pytest

    from app.characterization.executor import validate_observation
    from app.characterization.harnesses.python27 import tagged

    evidence = {"kind": "returned", "result": tagged(iter([1, 2]), describe_lazy=True), "stdout": ""}
    assert validate_observation(evidence, allow_type_only=True).result.type == "iterator"
    with pytest.raises(ValueError):
        validate_observation(evidence)
    with pytest.raises(ValueError):
        validate_observation({"kind": "returned", "result": {"type": "list", "value": [evidence["result"]]}, "stdout": ""})


def test_visible_regression_repairs_without_leaking_successful_holdout(monkeypatch):
    from app.differential.reference import prepare_reference

    source = "function f(x) { return [x]; }"
    rows = [(100_001 + i, "captured", returned("array", [{"type": "number", "value": str(100_001 + i)}]))
            for i in range(8)]
    ref = reference(Settings(), language="javascript", source=source, rows=rows)
    held = {case.arguments[0] for case in ref.dataset.cases if case.id in ref.holdout_ids}
    visible_bad = next(case.arguments[0] for case in ref.dataset.cases if case.id not in ref.holdout_ids)
    original = ref.dataset.model_dump_json()
    model = Mock()
    model.invoke.side_effect = [Mock(content="function f(x) { return [0]; }"), Mock(content=source)]
    model.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="")
    monkeypatch.setattr("app.agent.graph.get_llm", Mock(return_value=model))
    executor = Mock()

    def replay(runtime, code, row, timeout):
        value = row.arguments[0]
        actual = -1 if "[0]" in code and value == visible_bad else value
        return Capture("observed", returned("array", [{"type": "number", "value": str(actual)}]), 0)

    executor.run.side_effect = replay
    monkeypatch.setattr("app.differential.service.DockerExecutor", lambda: executor)
    events = []

    def observer(event):
        events.append(event)
        event.differential.cases[0].expected.result.value[0]["value"] = "observer mutation"

    actual = run_migration(source, "javascript", [], reference=ref, on_attempt=observer)
    assert actual["differential"].holdout.status == "passed" and actual["migration_status"] == "completed"
    assert events[0].differential.status == "regression_detected"
    assert events[1].differential.status == "equivalent_on_tested_inputs"
    repair_prompt = model.invoke.call_args.args[0][-1].content
    assert str(visible_bad) in repair_prompt
    assert all(str(value) not in repair_prompt for value in held)
    assert ref.dataset.model_dump_json() == original
    assert "observer mutation" not in actual["differential"].model_dump_json()


def test_demo_fixture_seeds_can_reach_behavioral_verification():
    from pathlib import Path
    import runpy

    from app.analyzer.validation import check_syntax, migration_findings
    from app.characterization.discovery import discover
    from app.characterization.input_generator import generate
    from app.characterization.models import Options

    script = Path(__file__).resolve().parents[2] / "examples" / "demo_live_agent_repair.py"
    examples = runpy.run_path(str(script))["SCENARIOS"]
    for name, (language, source, seed) in examples.items():
        functions, issues, _ = discover(source, language, 4)
        assert len(functions) == 1 and functions[0].supported, (name, issues, functions)
        assert generate(functions, language, Options(max_cases_per_function=3))
        assert not check_syntax(seed, language), name
        assert not migration_findings(seed, language), name
