from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from benchmarks.cases import corpus
from benchmarks.results import Ledger, aggregate


def test_corpus_covers_both_languages_and_multiple_repositories():
    cases = corpus()
    assert len(cases) >= 30
    assert len({case.id for case in cases}) == len(cases)
    assert {case.language for case in cases} == {"python", "javascript"}
    assert sum(len(case.source) > 1 for case in cases) >= 3
    for case in cases:
        assert case.unit
        assert case.differential or case.unsupported
        assert not {repr(item.args) for item in case.unit} & {repr(item.args) for item in case.differential}


def test_ledger_reserves_requests_durably_and_validates_configuration(tmp_path):
    ledger = Ledger(tmp_path, {"model": "example"}, 2)
    ledger.reserve("A/case")
    new_ledger = Ledger(tmp_path, {"model": "example"}, 2)
    assert new_ledger.count == 1
    request = new_ledger.reserve("A/case")
    new_ledger.finish(request, {"input_tokens": 42, "output_tokens": 5})
    with pytest.raises(RuntimeError, match="budget"):
        new_ledger.reserve("B/case")
    with pytest.raises(ValueError, match="configuration"):
        Ledger(tmp_path, {"model": "different"}, 2)


def test_infrastructure_errors_do_not_score_as_regressions():
    rows = [
        dict(strategy="A", status="evaluated", syntax_valid=True, unit="pass", differential="pass", migration_s=1),
        dict(strategy="A", status="evaluated", syntax_valid=True, unit="fail", differential="fail", migration_s=3),
        dict(strategy="A", status="infrastructure_error", syntax_valid=None, unit="error", differential="error"),
    ]
    result = aggregate(rows)["A"]
    assert result["behavioural_correctness_rate"] == 0.5
    assert result["regression_rate"] == 0.5
    assert result["independent_verification_coverage"] == pytest.approx(2 / 3)
    assert result["infrastructure_failures"] == 1
    assert result["p95_migration_s"] == 3


def test_evaluator_keeps_independent_observations_and_runtime_errors():
    from app.characterization.executor import Capture
    from app.characterization.models import Observation
    from benchmarks.evaluation import run_checks

    case = next(item for item in corpus() if item.id == "integer-division")
    observed = iter([
        Capture("observed", Observation(kind="returned", result={"type": "int", "value": "2"}, stdout=""), exit_code=0),
        Capture("observed", Observation(kind="returned", result={"type": "float", "value": "-2.5"}, stdout=""), exit_code=0),
        Capture("infrastructure_error", detail="Runtime unavailable"),
    ])

    class Runner:
        def run(self, runtime, source, case_input, timeout):
            assert runtime.id == "python3"
            return next(observed)

    result = run_checks(case, {}, executor=Runner())
    assert result["unit"] == "pass"
    assert result["differential"] == "fail"
    assert result["differential_checks_scored"] == 1
    assert result["infrastructure_error"]
    assert result["checks"][1]["input"] == (-5,)


def test_benchmark_summary_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    path = tmp_path / "summary.json"
    monkeypatch.setenv("BENCHMARK_SUMMARY_PATH", str(path))
    client = TestClient(app)
    assert client.get("/benchmarks/summary").json() == {"status": "unavailable"}
    path.write_text('{"configuration":{},"summary":{"A":{"runs":1}}}', encoding="utf-8")
    assert client.get("/benchmarks/summary").json()["summary"]["A"]["runs"] == 1


def test_paired_ablation_uses_only_shared_scored_cases():
    from benchmarks.results import paired_comparisons

    rows = [
        {"strategy": "D", "case": "shared", "unit": "pass", "differential": "pass"},
        {"strategy": "D-no-rag", "case": "shared", "unit": "pass", "differential": "fail"},
        {"strategy": "D", "case": "missing-ablation", "unit": "pass", "differential": "fail"},
        {"strategy": "D-no-rag", "case": "missing-ablation", "unit": "pass", "differential": "error"},
    ]
    assert paired_comparisons(rows)["D-no-rag"] == {
        "comparable_cases": 1, "d_pass_other_fail": 1, "other_pass_d_fail": 0, "difference": 1.0,
    }


def test_experiment_static_context_and_critique_are_process_local(monkeypatch):
    import json
    from app.agent import graph
    from app.agent.experiment import Experiment, experiment

    state = {"language": "python", "source_code": "print 1", "context": "", "findings": [
        {"rule_id": "py2-print-statement", "line": 1},
    ]}
    original = json.loads(graph._messages("migrate", state)[1].content)
    ablated = json.loads(graph._messages("migrate", {**state, "benchmark_without_static": True})[1].content)
    assert original["findings"]["total"] == 1
    assert "findings" not in ablated
    assert ablated["original_source"] == original["original_source"]

    class Graph:
        def invoke(self, initial, **kwargs):
            captured.append(initial)
            return {**initial, "final_code": initial["source_code"], "explanation": "", "revision_count": 0,
                    "migration_status": "failed", "attempt_count": 0, "llm_request_count": 0, "failure_reason": None}

    captured = []
    monkeypatch.setattr(graph, "migration_graph", Graph())
    token = experiment.set(Experiment(critique=False))
    try:
        graph.run_migration("print 1", "python", state["findings"])
    finally:
        experiment.reset(token)
    graph.run_migration("print 1", "python", state["findings"])
    assert captured[0]["benchmark_without_critique"] is True
    assert "benchmark_without_critique" not in captured[1]


def test_javascript_module_fixtures_can_supply_rag_context():
    from app.rag.chunker import chunk_file

    for path in ("style.cjs", "style.mjs"):
        chunks = chunk_file(path, "function formatLabel(value) { return value.trim(); }\n")
        assert chunks and chunks[0].language == "javascript"


def test_critique_baseline_preserves_source_and_withholds_oracle(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.agent.prompt import CRITIQUE_SYSTEM_PROMPT, PROPOSE_SYSTEM_PROMPT, REPAIR_SYSTEM_PROMPT
    from benchmarks import strategies

    case = next(item for item in corpus() if item.id == "loose-equality")
    candidate = "function evaluate(x) { return x === 1; }\nmodule.exports = { evaluate };"
    revision = candidate.replace("x === 1", "Number(x) === 1")
    prompts = []

    class Model:
        def invoke(self, messages):
            prompts.append((messages[0].content, json.loads(messages[1].content)))
            return SimpleNamespace(content=candidate if len(prompts) == 1 else revision)

        def with_structured_output(self, schema, method):
            def invoke(messages):
                prompts.append((messages[0].content, json.loads(messages[1].content)))
                return schema(verdict="revise", critique="Preserve tested coercion.")
            return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(strategies, "_index", lambda case: "benchmark-index")
    monkeypatch.setattr(strategies, "retrieve_context", lambda *args: [])
    result, evidence, _ = strategies.migrate(case, "C", SimpleNamespace(model=Model), 42)

    assert result[case.entry] == revision
    assert evidence["critique_revisions"] == 1
    assert [prompt for prompt, _ in prompts] == [PROPOSE_SYSTEM_PROMPT, CRITIQUE_SYSTEM_PROMPT, REPAIR_SYSTEM_PROMPT]
    assert all(data["original_source"] == case.source[case.entry] and "findings" in data for _, data in prompts)
    assert all(data.keys().isdisjoint({"unit", "differential", "expected", "arguments"}) for _, data in prompts)
