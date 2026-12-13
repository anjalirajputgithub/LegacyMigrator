"""Real sandbox replay. LLM responses are controlled in the repair demonstrations."""

import json
from pathlib import Path
import subprocess
from time import monotonic
from unittest.mock import Mock

import pytest

from app.api.routes.migrate import execute_migration
from app.characterization.discovery import discover
from app.characterization.executor import DockerExecutor, candidate_runtime, runtime_info
from app.characterization.input_generator import input_key
from app.characterization.models import Case, Input, Options, case_identifier
from app.characterization.service import characterize
from app.differential.models import Policy, Settings
from app.differential.reference import prepare_reference
from app.differential.service import verify_candidate
from app.models.schemas import MigrateRequest
from app.sandbox.docker_runner import DockerSandbox, docker_resource_error

pytestmark = pytest.mark.docker
FIXTURES = Path(__file__).with_name("samples") / "differential"
MANIFEST = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))

DEMO = {
    "python": (
        "def divide(a, b):\n    return a / b\n",
        "def divide(a, b):\n    return a / b\n",
        "def divide(a, b):\n    return a // b if isinstance(a, int) and isinstance(b, int) else a / b\n",
    ),
    "javascript": (
        "function coerces(value) { var one = 1; return value == one; }",
        "function coerces(value) { return value === 1; }",
        "const coerces = (value) => Number(value) === 1;",
    ),
}


@pytest.fixture(params=["python", "javascript"])
def supported_runtime(request, monkeypatch, tmp_path):
    language = request.param
    reason = docker_resource_error()
    if reason:
        pytest.skip(reason)
    original = runtime_info(language)
    if not original.enabled:
        pytest.skip("Python 2 original execution requires CHARACTERIZATION_ENABLE_PYTHON2=1.")
    for image in {original.image, candidate_runtime(language).image}:
        try:
            subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            pytest.skip(f"Required approved Docker image {image} is unavailable.")
    monkeypatch.setenv("CHARACTERIZATION_DATA_DIR", str(tmp_path / "datasets"))
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.db"))
    return language


def test_real_original_wrong_and_corrected_candidates(supported_runtime):
    language = supported_runtime
    source, wrong, correct = DEMO[language]
    dataset = characterize(source, language, Options(max_cases_per_function=3, max_total_cases=3))
    assert dataset.status == "completed", dataset.issues
    reference = prepare_reference(dataset, dataset.source_sha256, language, "captured", Settings())
    bad = verify_candidate(reference, wrong)
    assert bad.status == "regression_detected" and bad.counterexamples
    assert verify_candidate(reference, correct).status == "equivalent_on_tested_inputs"


def test_real_repair_with_controlled_llm(supported_runtime, monkeypatch, tmp_path):
    """Control only the model. Observe Docker calls while running the API's migration service."""
    language = supported_runtime
    source, wrong, correct = DEMO[language]
    llm = Mock()
    llm.invoke.side_effect = [Mock(content=wrong), Mock(content=correct)]
    reviewer = llm.with_structured_output.return_value
    reviewer.invoke.return_value = Mock(verdict="approve", critique="Review finished.")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    actual_run = DockerSandbox.run_original
    executions = []

    def record_and_run(self, runtime, code, harness, payload, timeout_s):
        result = actual_run(self, runtime, code, harness, payload, timeout_s)
        executions.append((runtime, code, json.loads(payload)["arguments"], result.exit_code))
        return result

    monkeypatch.setattr(DockerSandbox, "run_original", record_and_run)
    attempts = []
    response = execute_migration(MigrateRequest(
        language=language, code=source, characterization=Options(max_cases_per_function=3, max_total_cases=3),
        differential_verification=Settings(max_attempts=2, max_llm_calls=4, max_sandbox_s=120),
    ), on_attempt=attempts.append)
    assert response.migration_status == "completed" and response.verified and response.final_code == correct
    assert response.repair_count == 1 and response.llm_request_count == 4
    assert llm.invoke.call_count == reviewer.invoke.call_count == 2
    assert len(attempts) == 2 and [event.code for event in attempts] == [wrong, correct]
    assert all(event.history.syntax_valid and event.history.reviewer_verdict == "approve" for event in attempts)
    first, repaired = attempts
    assert first.differential.status == "regression_detected"
    assert repaired.history.repair_trigger == "differential"
    assert repaired.differential.status == "equivalent_on_tested_inputs"
    assert repaired.differential.matched_cases == len(response.characterization.cases) == 3
    repair = json.loads(llm.invoke.call_args.args[0][-1].content)
    assert repair["original_source"] == source and repair["previous_candidate"] == wrong
    examples = repair["differential_counterexamples"]
    assert examples
    observed = next((row for row in first.differential.counterexamples
                     if row.arguments == ((3, 2) if language == "python" else ("1",))), None)
    assert observed and observed.expected != observed.actual
    if language == "python":
        assert (observed.expected.result.value, observed.actual.result.value) == ("1", "1.5")
    else:
        assert (observed.expected.result.value, observed.actual.result.value) == (True, False)
    assert observed.model_dump(mode="json") in examples
    assert {row.case_id for row in first.differential.cases} == {row.case_id for row in repaired.differential.cases}
    assert [row.expected for row in first.differential.cases] == [row.expected for row in repaired.differential.cases]
    saved = tmp_path / "datasets" / (response.characterization.dataset_id + ".json")
    assert json.loads(saved.read_text(encoding="utf-8")) == response.characterization.model_dump(mode="json")
    expected_args = [list(case.arguments) for case in response.characterization.cases for _ in range(2)]
    assert len(executions) == 18
    for offset, runtime, code in ((0, runtime_info(language).id, source),
                                  (6, candidate_runtime(language).id, wrong),
                                  (12, candidate_runtime(language).id, correct)):
        assert executions[offset:offset + 6] == [(runtime, code, args, 0) for args in expected_args]


def test_semantic_fixture_manifest_from_original_execution(supported_runtime):
    language = supported_runtime
    fixture = MANIFEST[language]
    source, bad, good = [(FIXTURES / fixture[key]).read_text(encoding="utf-8") for key in ("original", "bad", "good")]
    functions, _, _ = discover(source, language, 24)
    named = {function.name: function for function in functions}
    # Generate a dataset via the real original harness using the manifest's
    # inputs, including inputs that deterministic probes may not choose.
    from app.characterization.models import Dataset, source_hash

    digest = source_hash(source)
    runtime = runtime_info(language)
    options = Options(max_total_cases=24)
    executor = DockerExecutor()
    cases = []
    for name, arguments, expected_bad, expected_good in fixture["cases"]:
        if not named[name].supported:
            assert expected_bad == expected_good == "unsupported"
            continue
        inputs = Input(function=name, arguments=tuple(arguments), strategy="baseline")
        observations = [executor.run(runtime, source, inputs, 15) for _ in range(2)]
        assert all(observation.status == "observed" for observation in observations), observations
        if observations[0].observation != observations[1].observation:
            assert expected_bad == expected_good == "nondeterministic"
            continue
        assert not named[name].nondeterminism_risks, "Nondeterminism fixture unexpectedly matched twice."
        case_id = case_identifier(digest, runtime.id, options.seed, name, input_key(inputs.arguments))
        cases.append(Case(id=case_id, **inputs.model_dump(), seed=options.seed, source_sha256=digest, runtime=runtime.id,
                          status="captured", executions=2, exit_code=0, expected=observations[0].observation))
    data = Dataset(status="partial", language=language, runtime=runtime, source_sha256=digest,
                   options=options, functions=tuple(functions), discovery_truncated=False,
                   unsupported_functions=tuple(f.name for f in functions if not f.supported),
                   supported_functions=sum(f.supported for f in functions), generated_cases=len(cases),
                   captured_cases=len(cases), nondeterministic_cases=0, execution_errors=0,
                   llm_input_requests=0, duration_s=0, issues=(), cases=tuple(cases))
    reference = prepare_reference(data, digest, language, "captured", Settings(max_cases=24, max_sandbox_s=120, comparison_policy=Policy(compare_exception_messages=False)))
    expected = {(name, input_key(args)): (a, b) for name, args, a, b in fixture["cases"]}
    for side, code in enumerate((bad, good)):
        results = verify_candidate(reference, code, deadline=monotonic() + 120)
        for case in results.cases:
            assert case.status == expected[(case.function, input_key(case.arguments))][side], case
