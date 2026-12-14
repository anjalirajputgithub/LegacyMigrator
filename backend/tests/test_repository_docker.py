"""Repository observations and test execution through the real restricted Docker runner."""

import json
from pathlib import Path
import subprocess
from time import monotonic
from unittest.mock import Mock

import pytest

from app.characterization.executor import candidate_runtime, runtime_info
from app.repository.ingestion import ingest_files
from app.repository.models import MigrationOptions, SourceFile
from app.repository.orchestrator import migrate_snapshot
from app.repository.planner import analyze_snapshot, create_plan
from app.repository.verification import capture_original, verify_repository
from app.sandbox.docker_runner import DockerSandbox, docker_resource_error

pytestmark = pytest.mark.docker
EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "repository"
CASES = {
    "python": (
        "shop/pricing.py",
        "def unit_price(total, units):\n    return total / units + 0\n",
        "def unit_price(total, units):\n    return total // units if isinstance(total, int) and isinstance(units, int) else total / units\n",
        "receipt.py",
    ),
    "javascript": (
        "pricing.cjs",
        "function eligible(value) { return value === 1; }\nmodule.exports = { eligible };\n",
        "function eligible(value) { return Number(value) === 1; }\nmodule.exports = { eligible };\n",
        "receipt.cjs",
    ),
}


@pytest.fixture(params=CASES)
def runtime(request):
    language = request.param
    if issue := docker_resource_error():
        pytest.skip(issue)
    legacy = runtime_info(language)
    if not legacy.enabled:
        pytest.skip("Python 2 original execution requires CHARACTERIZATION_ENABLE_PYTHON2=1.")
    for image in {legacy.image, candidate_runtime(language).image}:
        try:
            subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            pytest.skip(f"Required approved Docker image {image} is unavailable.")
    return language


def workflow(language):
    directory = EXAMPLES / language
    snapshot = ingest_files([SourceFile(path=file.relative_to(directory).as_posix(), content=file.read_text())
                             for file in sorted(directory.rglob("*")) if file.suffix in {".py", ".cjs"}])
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    settings = MigrationOptions(max_execution_s=240, max_differential_cases=9)
    return snapshot, analysis, plan, settings


def test_cross_file_original_wrong_and_corrected(runtime):
    path, wrong, correct, entry = CASES[runtime]
    snapshot, analysis, plan, settings = workflow(runtime)
    deadline = monotonic() + settings.max_execution_s
    oracle = capture_original(snapshot, analysis, plan, settings, deadline)
    assert any(name == entry for name, _ in oracle.references), oracle.issues
    bad = verify_repository(snapshot, {**snapshot.files, path: wrong.encode()}, analysis, plan, settings, oracle, deadline)
    assert bad.status == "regression_detected" and bad.counterexamples
    assert any(path in example["dependencies"] and example["source_file"] == entry
               for example in bad.counterexamples)
    good = verify_repository(snapshot, {**snapshot.files, path: correct.encode()}, analysis, plan, settings, oracle, deadline)
    assert good.status == "verified_on_tested_behaviour", good.model_dump()
    assert good.entrypoints[entry]["status"] == "equivalent_on_tested_inputs"
    assert oracle.source_sha256 == snapshot.source_sha256


def test_repository_repair_with_controlled_llm(runtime, monkeypatch):
    path, wrong, correct, entry = CASES[runtime]
    snapshot, analysis, plan, settings = workflow(runtime)
    llm = Mock()
    llm.invoke.side_effect = [Mock(content=correct)]
    llm.with_structured_output.return_value.invoke.return_value = Mock(verdict="approve", critique="Reviewed.")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    output = migrate_snapshot(snapshot, analysis, plan, settings, controlled_seed=(path, wrong))
    report = output.report
    assert report.status == "completed", report.model_dump()
    assert report.llm_requests == 2 and output.candidate[path].decode().rstrip("\r\n") == correct.rstrip("\r\n")
    assert report.proposal_origin == "controlled_seed" and report.repository_repair_attempts == 1
    assert report.remaining_repair_budget == 0
    [repair] = report.repair_history
    assert repair["before_verification"]["status"] == "regression_detected"
    assert repair["verification"]["entrypoints"][entry]["status"] == "equivalent_on_tested_inputs"
    assert repair["status"] == "accepted"
    prompt = json.loads(llm.invoke.call_args.args[0][-1].content)
    assert prompt["previous_candidate"] == wrong
    assert prompt["original_source"] == snapshot.files[path].decode()
    assert "visible_counterexamples" in str(prompt)
    assert all(item["partition"] == "visible" for item in json.loads(prompt["repository_verification_feedback"])["visible_counterexamples"])


def test_repository_native_runner_tests(runtime):
    if runtime == "python":
        files = {"lib.py": b"def price(): return 2\n",
                 "test_lib.py": b"import unittest\nfrom lib import price\nclass Pricing(unittest.TestCase):\n def test_price(self): self.assertEqual(price(), 2)\n"}
    else:
        files = {"lib.cjs": b"exports.price = () => 2;\n",
                 "lib.test.cjs": b"const {test} = require('node:test');\nconst a = require('node:assert/strict');\ntest('price', () => a.equal(require('./lib.cjs').price(), 2));\n"}
    outcome = DockerSandbox().run_repository(candidate_runtime(runtime).id, files, 30)
    assert outcome.status == "passed" and outcome.tests_run == 1, outcome
