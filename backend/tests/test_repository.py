from io import BytesIO
import stat
from zipfile import ZipFile, ZipInfo

import pytest

from app.repository.ingestion import ingest_files, ingest_zip, RepositoryInputError
from app.repository.models import SourceFile
from app.repository.planner import analyze_snapshot, create_plan


def files(**entries):
    return [SourceFile(path=name.replace("__", "/"), content=value) for name, value in entries.items()]


@pytest.mark.parametrize("path", ["../file.py", "C:/file.py", "/file.py", "dir\\file.py", "a/../file.py", "con.txt"])
def test_invalid_portable_paths(path):
    with pytest.raises(RepositoryInputError):
        ingest_files([SourceFile(path=path, content="print(1)")])


def test_sensitive_files_omitted_and_collisions_rejected():
    snapshot = ingest_files([
        SourceFile(path=".env", content="GROQ_API_KEY=secret"), SourceFile(path="app.py", content="x = 1"),
        SourceFile(path="README.md", content="Notes"),
    ])
    assert sorted(snapshot.files) == ["README.md", "app.py"]
    assert snapshot.excluded[0].path == ".env"
    with pytest.raises(RepositoryInputError):
        ingest_files([SourceFile(path="APP.py", content=""), SourceFile(path="app.py", content="")])


def test_zip_symlink_is_rejected_before_writing():
    archive = BytesIO()
    with ZipFile(archive, "w") as stream:
        link = ZipInfo("linked.py")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        stream.writestr(link, "target.py")
    with pytest.raises(RepositoryInputError):
        ingest_zip(archive.getvalue())


def test_graph_orders_dependencies_first_and_keeps_cycles():
    snapshot = ingest_files([
        SourceFile(path="main.py", content="from pkg import left"),
        SourceFile(path="pkg/__init__.py", content=""),
        SourceFile(path="pkg/left.py", content="from . import right\ndef f(x): return x / 2"),
        SourceFile(path="pkg/right.py", content="from . import left\ndef g(x): return xrange(x)"),
    ])
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    assert any(set(batch.files) == {"pkg/left.py", "pkg/right.py"} and batch.cyclic for batch in plan.batches)
    assert plan.order.index("pkg/left.py") < plan.order.index("main.py")
    assert "main.py" in next(item for item in analysis.impacts if item.path == "pkg/right.py").transitive_dependents


def test_bad_dependency_blocks_consumers_but_independent_file_can_migrate(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.repository.models import MigrationOptions
    from app.repository.orchestrator import migrate_snapshot, RunOutput

    snapshot = ingest_files([
        SourceFile(path="shared.js", content="var value = 1;"),
        SourceFile(path="main.js", content="var shared = require('./shared');"),
        SourceFile(path="alone.js", content="var independent = 3;"),
    ])
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    sent = []

    def migrate(request, *, repository):
        sent.append((request.code, repository))
        failed = "value = 1" in request.code
        return SimpleNamespace(migration_status="failed" if failed else "completed",
            final_code=request.code.replace("var", "const"), llm_request_count=1, failure_reason=None,
            infrastructure_failure=False, syntax_valid=not failed, reviewer_verdict="approve",
            findings_after=0, verification=SimpleNamespace(status="skipped"))

    monkeypatch.setattr("app.repository.orchestrator.execute_migration", migrate)
    result = migrate_snapshot(snapshot, analysis, plan, MigrationOptions(
        automatic_characterization=False, differential_verification=False, repository_tests=False,
    ))
    assert isinstance(result, RunOutput)
    statuses = {file.path: file.status for file in result.report.files}
    assert statuses == {"alone.js": "migrated", "main.js": "blocked", "shared.js": "failed"}
    assert result.report.status == "partial"
    assert result.candidate["main.js"] == snapshot.files["main.js"] and len(sent) == 2


def test_patch_preserves_no_final_newline_and_space_names(tmp_path):
    import subprocess
    from app.repository.artifacts import unified_patch, candidate_zip

    old = {"with space.js": b"var n = 1;"}
    new = {"with space.js": b"const n = 1;\n"}
    (tmp_path / "with space.js").write_bytes(old["with space.js"])
    payload = unified_patch(old, new)
    subprocess.run(["git", "apply", "--check", "-"], input=payload, cwd=tmp_path, check=True)
    assert ZipFile(BytesIO(candidate_zip(new))).read("with space.js") == new["with space.js"]


def test_module_exports_cannot_disappear_and_esm_paths_require_suffix():
    from app.repository.orchestrator import _interface_changes
    from app.repository.scanner import scan_file

    old, _ = scan_file("shared.js", b"function value(x) { return x; } module.exports = {value};")
    new, _ = scan_file("shared.js", b"function value(x) { return x; }")
    assert any("export" in change for change in _interface_changes(old, set(), new, []))
    snapshot = ingest_files([
        SourceFile(path="shared.js", content="export function value(x) { return x; }"),
        SourceFile(path="main.mjs", content="import {value} from './shared';"),
    ])
    assert analyze_snapshot("a" * 32, snapshot).dependencies[0].status == "unresolved"


def test_windows_line_endings_are_not_a_credential():
    from app.repository.ingestion import contains_secret

    assert not contains_secret("const value = 2;\r\n")


def test_repository_api_round_trip_stale_plan_filtered_archive_and_metrics(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setenv("REPOSITORY_DATA_DIR", str(tmp_path / "repos"))
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    with TestClient(app) as client:
        archive = BytesIO()
        with ZipFile(archive, "w") as stream:
            stream.writestr("app.py", "def unchanged(x):\n    return x\n")
            stream.writestr(".env", "API_KEY=example-do-not-include")
            stream.writestr("README.md", "Example original")
        result = client.post("/repositories/analyze/zip", content=archive.getvalue(),
                             headers={"Content-Type": "application/zip"})
        assert result.status_code == 200, result.text
        analysis = result.json()
        key = {"repository_id": analysis["repository_id"]}
        plan = client.post("/repositories/plan", json=key).json()
        request = {**key, "plan_id": plan["plan_id"], "source_sha256": "0" * 64}
        assert client.post("/repositories/migrate", json=request).status_code == 409
        request["source_sha256"] = analysis["source_sha256"]
        result = client.post("/repositories/migrate", json=request)
        assert result.status_code == 200, result.text
        report = result.json()
        assert report["status"] == "no_changes" and report["llm_requests"] == 0
        prefix = f"/repositories/{key['repository_id']}"
        assert client.get(f"{prefix}/report").json() == report
        assert client.get(f"{prefix}/artifacts/not-an-id").status_code == 404
        archive = client.get(f"{prefix}/artifacts/{report['artifacts']['archive']}")
        assert ZipFile(BytesIO(archive.content)).namelist() == ["README.md", "app.py"]
        assert client.get("/metrics").json()["repository"]["attempts"] == 1


def test_repository_repair_replays_immutable_reference_and_uses_previous_candidate(monkeypatch):
    from types import SimpleNamespace
    from app.repository.models import MigrationOptions, Verification
    from app.repository.orchestrator import migrate_snapshot

    snapshot = ingest_files(files(**{
        "shared.js": "var score = 1;",
        "consumer.js": "const shared = require('./shared'); function out() { return shared.score; } module.exports = {out};",
    }))
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    seen = []
    reference = SimpleNamespace(source_sha256=snapshot.source_sha256, issues=(), references=())

    def migrate(request, *, repository):
        seen.append(repository)
        return SimpleNamespace(migration_status="completed", final_code="const score = 1;" if repository.repair_feedback
            else "const score = 2;", llm_request_count=2, infrastructure_failure=False, syntax_valid=True,
            reviewer_verdict="approve", findings_after=0, verification=SimpleNamespace(status="skipped"))

    def verify(original, candidate, analysis, plan, options, oracle, deadline):
        assert original is snapshot and oracle is reference
        assert original.files["shared.js"] == b"var score = 1;"
        if candidate["shared.js"] == b"const score = 2;":
            return Verification(status="regression_detected", comparisons=1, regressions=1, counterexamples=(
                {"partition": "visible", "arguments": [4], "source_file": "consumer.js", "dependencies": ["shared.js"]},
                {"partition": "holdout", "arguments": ["SECRET_HOLDOUT"], "source_file": "consumer.js", "dependencies": ["shared.js"]},
            ))
        return Verification(status="verified_on_tested_behaviour", comparisons=1, covered_files=("shared.js", "consumer.js"))

    monkeypatch.setattr("app.repository.orchestrator.execute_migration", migrate)
    monkeypatch.setattr("app.repository.orchestrator.capture_original", lambda *args: reference)
    monkeypatch.setattr("app.repository.orchestrator.verify_repository", verify)
    result = migrate_snapshot(snapshot, analysis, plan, MigrationOptions(max_llm_requests=4))
    assert result.report.status == "completed"
    assert len(seen) == 2 and seen[0].deadline == seen[1].deadline
    assert seen[1].max_llm_calls == 2 and seen[1].previous_candidate == "const score = 2;"
    assert '"arguments": [4]' in seen[1].repair_feedback and "SECRET_HOLDOUT" not in seen[1].repair_feedback
    assert result.report.repair_history[0]["before_verification"]["regressions"] == 1
    assert result.report.repair_history[0]["status"] == "accepted"


def test_archive_limits_and_snapshot_hashing(monkeypatch):
    raw = BytesIO()
    with ZipFile(raw, "w") as stream:
        stream.writestr("main.py", "print(1)\n")
    monkeypatch.setenv("REPOSITORY_MAX_ARCHIVE_BYTES", str(len(raw.getvalue()) - 1))
    with pytest.raises(RepositoryInputError, match="archive byte limit"):
        ingest_zip(raw.getvalue())
    items = files(**{"main.py": "from worker import run", "worker.py": "def run(): return 1"})
    snapshot = ingest_files(items)
    assert snapshot.source_sha256 == ingest_files(list(reversed(items))).source_sha256
    assert snapshot.source_sha256 != ingest_files([items[0], items[1].model_copy(
        update={"content": "def run(): return 2"})]).source_sha256


def test_context_prefers_current_dependency_and_reports_unsupported_imports():
    from app.repository.orchestrator import build_context

    entries = {"pricing.cjs": "exports.quote = function(x) { var n = 3; return x + n; };",
               "checkout.cjs": "const {quote} = require('./pricing.cjs'); const remote = require('external');"}
    snapshot = ingest_files(files(**entries))
    analysis = analyze_snapshot("b" * 32, snapshot)
    plan = create_plan(analysis)
    batch = next(item for item in plan.batches if "checkout.cjs" in item.files)
    active = {**snapshot.files, "pricing.cjs": b"exports.quote = function(x) { return x + 30; };"}
    context = build_context("checkout.cjs", snapshot.files, active, analysis, plan, batch, 240)
    assert "(current migrated)" in context and "x + 30" in context and "var n = 3" not in context
    assert len(context) <= 240
    assert any("external external" in warning for warning in plan.warnings)


def test_failed_circular_component_discards_staged_files(monkeypatch):
    from types import SimpleNamespace
    from app.repository.models import MigrationOptions
    from app.repository.orchestrator import migrate_snapshot

    snapshot = ingest_files(files(**{
        "left.js": "var right = require('./right');",
        "right.js": "var left = require('./left');",
    }))
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    assert plan.cycles == (("left.js", "right.js"),)

    def migrate(request, *, repository):
        failed = "var left" in request.code
        return SimpleNamespace(migration_status="failed" if failed else "completed",
            final_code=request.code.replace("var", "const"), llm_request_count=2, failure_reason=None,
            infrastructure_failure=False, syntax_valid=not failed, reviewer_verdict="approve",
            findings_after=0, verification=SimpleNamespace(status="skipped"))

    monkeypatch.setattr("app.repository.orchestrator.execute_migration", migrate)
    options = MigrationOptions(automatic_characterization=False, differential_verification=False, repository_tests=False)
    result = migrate_snapshot(snapshot, analysis, plan, options)
    assert result.candidate == snapshot.files and not result.report.modified_files
    assert result.report.status == "failed"
    assert {file.path: file.status for file in result.report.files} == {"left.js": "needs_review", "right.js": "failed"}


def test_repository_replay_uses_same_inputs_and_complete_snapshot(monkeypatch):
    import json
    from time import monotonic
    from types import SimpleNamespace

    from app.characterization.executor import MARKER
    from app.repository.models import MigrationOptions
    from app.repository.verification import capture_original, verify_repository
    from app.sandbox.docker_runner import RunResult

    snapshot = ingest_files(files(**{
        "util.cjs": "function value(x) { var n = 1; return x === n; }\nmodule.exports = {value};",
        "app.cjs": "const {value} = require('./util.cjs');\nfunction app(x) { return value(x); }\nmodule.exports = {app};",
    }))
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    options = MigrationOptions(max_differential_cases=6, repository_tests=False)
    calls = []

    def run(runtime, payload, time_limit, *, harness, request):
        data = json.loads(request)
        assert payload.keys() == snapshot.files.keys()
        assert runtime == "node" and time_limit > 0 and "runRepository" in harness
        calls.append((data["target"], data["repository_entry"], data["arguments"]))
        regresses = data["target"] and data["repository_entry"] == "app.cjs"
        observation = {"kind": "returned", "result": {"type": "bool", "value": not regresses},
                       "stdout": "", "stdout_encoding": "utf-8"}
        return RunResult("passed", MARKER + json.dumps({"status": "observed", "observation": observation}),
                         exit_code=0)

    monkeypatch.setattr("app.repository.verification.get_sandbox", lambda: SimpleNamespace(run_repository=run))
    deadline = monotonic() + 10
    reference = capture_original(snapshot, analysis, plan, options, deadline)
    candidate = {**snapshot.files, "util.cjs": snapshot.files["util.cjs"].replace(b"var", b"const")}
    report = verify_repository(snapshot, candidate, analysis, plan, options, reference, deadline)
    assert report.status == "regression_detected" and report.regressions == 3 and report.comparisons == 6
    assert report.counterexamples[0]["source_file"] == "app.cjs"
    assert report.counterexamples[0]["dependencies"] == ["util.cjs"]
    original = sorted((path, json.dumps(args)) for target, path, args in calls if not target)
    replayed = sorted((path, json.dumps(args)) for target, path, args in calls if target)
    assert original == replayed and len(original) == 12
    assert snapshot.files["util.cjs"] != candidate["util.cjs"]


def test_rejected_proposal_does_not_verify_original_as_migrated(monkeypatch):
    from types import SimpleNamespace
    from app.repository.models import MigrationOptions
    from app.repository.orchestrator import migrate_snapshot
    from app.repository.verification import Oracle

    snapshot = ingest_files(files(**{"pricing.py": "def price(a,b): return a / b"}))
    analysis = analyze_snapshot("a" * 32, snapshot)
    monkeypatch.setattr("app.repository.orchestrator.execute_migration", lambda *args, **kwargs: SimpleNamespace(
        migration_status="needs_review", failure_reason="Reviewer unavailable.", infrastructure_failure=True,
        llm_request_count=1, syntax_valid=True, reviewer_verdict=None, findings_after=0,
        verification=SimpleNamespace(status="skipped"), repair_count=0, syntax_errors=[],
    ))
    monkeypatch.setattr("app.repository.orchestrator.capture_original",
                        lambda *args: Oracle(snapshot.source_sha256, (), ()))
    def unexpected_replay(*args):
        pytest.fail("Rejected proposal left no staged candidate to verify.")
    monkeypatch.setattr("app.repository.orchestrator.verify_repository", unexpected_replay)
    result = migrate_snapshot(snapshot, analysis, create_plan(analysis), MigrationOptions())
    assert result.candidate == snapshot.files
    assert result.report.status == "needs_review"
    assert result.report.verification.status == "skipped"
    assert "No candidate" in result.report.repair_stop_reason
    assert result.report.llm_requests == 1


def test_replay_preserves_visible_evidence_when_holdout_has_same_mismatch():
    from app.characterization.models import Observation
    from app.differential.models import CaseResult, Difference, Settings
    from app.repository.verification import _entrypoint_examples

    expected = Observation.model_validate({"kind": "returned", "result": {"type": "bool", "value": True},
                                          "stdout": "", "stdout_encoding": "utf-8"})
    actual = expected.model_copy(update={"result": expected.result.model_copy(update={"value": False})})
    first = CaseResult(case_id="held", function="f", arguments=("hidden",), partition="holdout",
                       status="mismatched", expected=expected, actual=actual,
                       difference=Difference(category="return_value_mismatch", path="$", detail="Mismatch."))
    second = first.model_copy(update={"case_id": "visible", "arguments": ("public",), "partition": "visible"})
    examples = _entrypoint_examples((first, second), Settings())
    assert {case.case_id for case in examples} == {"held", "visible"}


def test_commonjs_direct_named_function_is_discoverable():
    from app.repository.verification import _discovery

    source = "exports.quote = function (amount) { return amount * 2; };"
    snapshot = ingest_files(files(**{"pricing.cjs": source}))
    analysis = analyze_snapshot("a" * 32, snapshot)
    functions, issues, truncated = _discovery(source, analysis.files[0], analysis.dependencies)
    assert not issues and not truncated
    assert [(item.name, item.supported) for item in functions] == [("quote", True)]


@pytest.mark.parametrize(("scenario", "attempts", "stop"), [
    ("fixed", 1, "passed"),
    ("persistent", 2, "budget"),
    ("holdout", 0, "held-out"),
    ("infrastructure", 0, "infrastructure"),
])
def test_developer_seed_exercises_repository_repair_routing(monkeypatch, scenario, attempts, stop):
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.characterization.executor import MARKER
    from app.repository.models import MigrationOptions
    from app.repository.orchestrator import migrate_snapshot
    from app.sandbox.docker_runner import RunResult

    original = "function score(x) { var n = 1; return x + n; }\nmodule.exports = {score};\n"
    seed = original.replace("var n = 1", "const n = 2")
    correction = original.replace("var n = 1", "const n = 1")
    snapshot = ingest_files(files(**{
        "util.cjs": original,
        "app.cjs": "const {score} = require('./util.cjs');\nfunction app(x) { return score(x); }\nmodule.exports = {app};",
    }))
    analysis = analyze_snapshot("a" * 32, snapshot)
    plan = create_plan(analysis)
    llm = Mock()
    llm.invoke.return_value = Mock(content=correction if scenario == "fixed" else seed)
    llm.with_structured_output.return_value.invoke.return_value = SimpleNamespace(verdict="approve", critique="Approved.")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **_: llm)
    monkeypatch.setattr("app.agent.graph.check_syntax", lambda *args: [])
    def run(runtime, payload, timeout, *, harness, request):
        data = json.loads(request)
        if data["target"] and scenario == "infrastructure":
            return RunResult("error", "Sandbox runtime unavailable.")
        regresses = payload["util.cjs"].strip() == seed.encode().strip()
        expected = {"kind": "returned", "result": {"type": "bool", "value": not regresses},
                    "stdout": "", "stdout_encoding": "utf-8"}
        return RunResult("passed", MARKER + json.dumps({"status": "observed", "observation": expected}), exit_code=0)
    monkeypatch.setattr("app.repository.verification.get_sandbox", lambda: SimpleNamespace(run_repository=run))
    result = migrate_snapshot(snapshot, analysis, plan,
        MigrationOptions(max_differential_cases=8 if scenario == "holdout" else 6, max_repository_repairs=2,
                         max_llm_requests=4, repository_tests=False), controlled_seed=("util.cjs", seed))
    report = result.report
    assert report.repository_repair_attempts == attempts == len(report.repair_history)
    assert report.remaining_repair_budget == 2 - attempts
    assert stop in report.repair_stop_reason
    assert llm.invoke.call_count == attempts
    assert report.llm_requests == attempts * 2
    assert result.report.status == ("completed" if scenario == "fixed" else "needs_review")
    assert snapshot.files["util.cjs"] == original.encode()
    if attempts:
        prompt = json.loads(llm.invoke.call_args.args[0][-1].content)
        feedback = json.loads(prompt["repository_verification_feedback"])
        assert prompt["previous_candidate"].rstrip() == seed.rstrip() and prompt["original_source"] == original
        assert all(case["partition"] == "visible" for case in feedback["visible_counterexamples"])


def test_repository_test_start_failure_is_explained(monkeypatch):
    from time import monotonic
    from types import SimpleNamespace

    from app.repository.models import MigrationOptions
    from app.repository.verification import Oracle, verify_repository

    snapshot = ingest_files(files(**{"lib.py": "def price(a,b): return a/b", "test_lib.py": "import lib"}))
    analysis = analyze_snapshot("a" * 32, snapshot)

    def unavailable(*args):
        raise OSError("unavailable")

    monkeypatch.setattr("app.repository.verification.get_sandbox", lambda: SimpleNamespace(run_repository=unavailable))
    result = verify_repository(snapshot, {**snapshot.files, "lib.py": b"def price(a,b): return a//b"}, analysis,
        create_plan(analysis), MigrationOptions(), Oracle(snapshot.source_sha256, (), ()), monotonic() + 10)
    assert result.status == "error" and result.infrastructure_errors == 1
    assert "python repository test sandbox could not start." in result.issues


@pytest.mark.parametrize("budget", [2, 3])
def test_repository_repairs_python_interface_before_staging(monkeypatch, budget):
    import json
    from unittest.mock import Mock

    from app.repository.models import MigrationOptions, Verification
    from app.repository.orchestrator import migrate_snapshot

    original = "def unit_price(total, units):\n    return total / units"
    rejected = "def unit_price(total: int, units: int):\n    return total // units"
    corrected = "def unit_price(total, units):\n    return total // units"
    snapshot = ingest_files(files(**{"pricing.py": original, "receipt.py":
        "from pricing import unit_price\ndef receipt(): return unit_price(5, 2)"}))
    analysis = analyze_snapshot("a" * 32, snapshot)
    llm = Mock()
    llm.invoke.side_effect = [Mock(content=rejected), Mock(content=corrected)]
    reviewer = llm.with_structured_output.return_value
    reviewer.invoke.return_value = Mock(verdict="approve", critique="Reviewed.")
    monkeypatch.setattr("app.agent.graph.get_llm", lambda **kwargs: llm)
    verification = Mock(return_value=Verification(status="verified_on_tested_behaviour",
                                                 comparisons=1, covered_files=("pricing.py",)))
    monkeypatch.setattr("app.repository.orchestrator.verify_repository", verification)
    options = MigrationOptions(max_llm_requests=budget, automatic_characterization=False)
    result = migrate_snapshot(snapshot, analysis, create_plan(analysis), options)

    if budget == 3:
        assert result.report.status == "completed"
        assert result.report.file_repair_attempts == 1
        assert result.report.llm_requests == budget
        assert result.candidate["pricing.py"] == corrected.encode()
        feedback = json.loads(llm.invoke.call_args.args[0][-1].content)
        assert feedback["interface_changes"] == ["Changed signature of public symbol unit_price."]
        reviewer.invoke.assert_called_once()
        assert verification.call_args.args[1]["pricing.py"] == corrected.encode()
    else:
        assert result.report.status == "needs_review"
        assert result.report.verification.status == "skipped"
        assert result.candidate == snapshot.files
        assert result.report.files[0].interface_changes == ("Changed signature of public symbol unit_price.",)
        reviewer.invoke.assert_not_called()
        verification.assert_not_called()
