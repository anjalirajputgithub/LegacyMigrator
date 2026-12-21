"""Apply the same independent, sandboxed checks to every proposed candidate."""
from hashlib import sha256
from types import SimpleNamespace

from app.analyzer.validation import SyntaxCheckUnavailable, check_syntax, compare_findings, migration_findings
from app.characterization.executor import candidate_runtime
from app.characterization.models import Observation
from app.differential.comparator import compare
from app.differential.models import Policy
from app.repository.ingestion import ingest_files
from app.repository.models import SourceFile
from app.repository.planner import analyze_snapshot, create_plan
from app.repository.verification import RepositoryExecutor


def typed(value, language):
    node = language == "javascript"
    if value is None:
        return {"type": "null", "value": None}
    if type(value) is bool:
        return {"type": "bool", "value": value}
    if type(value) in {int, float}:
        kind = "number" if node else "int" if type(value) is int else "float"
        return {"type": kind, "value": str(value)}
    if type(value) is str:
        return {"type": "string", "value": value}
    if type(value) is dict:
        pairs = [[key if node else typed(key, language), typed(item, language)] for key, item in value.items()]
        return {"type": "object" if node else "dict", "value": pairs}
    kind = "array" if node else "tuple" if type(value) is tuple else "list"
    return {"type": kind, "value": [typed(item, language) for item in value]}


def expectation(example, language):
    if example.exception:
        return Observation(kind="raised", exception={"category": example.exception, "message": ""}, stdout=example.stdout)
    if example.type in {"nan", "-inf"}:
        result = {"type": "number", "value": "NaN" if example.type == "nan" else "-Infinity"}
    elif example.type:
        result = {"type": example.type, "value": example.value}
    else:
        result = typed(example.value, language)
    return Observation(kind="returned", result=result, stdout=example.stdout)


def static(case, files):
    errors, findings, resolved = [], 0, 0
    for path, source in case.source.items():
        if not path.endswith((".py", ".js", ".cjs", ".mjs")):
            continue
        before = migration_findings(source, case.language)
        findings += len(before)
        candidate = files.get(path)
        if candidate is None:
            errors.append(f"Missing original source path {path}.")
            continue
        syntax = check_syntax(candidate, case.language)
        errors.extend(f"{path}: {message}" for message in syntax)
        resolved += compare_findings(before, migration_findings(candidate, case.language), syntax, not syntax).fixed
    return {"syntax_valid": not errors, "syntax_errors": errors, "legacy_issues": findings,
            "issues_resolved": resolved if not errors else 0}


def run_checks(case, files, *, executor=None):
    runner = executor or RepositoryExecutor({key: value.encode() for key, value in files.items()}, case.entry, target=True)
    runtime = candidate_runtime(case.language)
    policy = Policy(compare_exception_messages=False)
    checks = []
    suites = {}
    for suite in ("unit", "differential"):
        examples = getattr(case, suite)
        for index, example in enumerate(examples):
            expected = expectation(example, case.language)
            capture = runner.run(runtime, "", SimpleNamespace(function=case.function, arguments=example.args), 12)
            result = {"suite": suite, "index": index, "input": example.args, "duration_s": capture.duration_s,
                      "expected": expected.model_dump(mode="json"), "exit_code": capture.exit_code}
            status = capture.status
            if status == "observed":
                difference = compare(expected, capture.observation, policy)
                status = "fail" if difference or capture.exit_code != 0 else "pass"
                result["actual"] = capture.observation.model_dump(mode="json")
                if difference:
                    result["difference"] = difference.model_dump(mode="json")
            elif status in {"missing_entrypoint", "exited"}:
                status = "fail"
            checks.append({**result, "status": status, "detail": capture.detail})
        statuses = [item["status"] for item in checks if item["suite"] == suite]
        suites[suite] = ("fail" if "fail" in statuses else "pass" if statuses and all(
            status == "pass" for status in statuses) else "incomplete")
    suites["checks"] = checks
    suites["infrastructure_error"] = any(item["status"] == "infrastructure_error" for item in checks)
    suites["differential_checks_scored"] = sum(
        item["suite"] == "differential" and item["status"] in {"pass", "fail"} for item in checks)
    suites["differential_checks_passed"] = sum(
        item["suite"] == "differential" and item["status"] == "pass" for item in checks)
    return suites


def evaluate(case, files):
    try:
        result = static(case, files)
    except SyntaxCheckUnavailable as error:
        return {"status": "infrastructure_error", "infrastructure_error": True, "reason": str(error)}
    if not result["syntax_valid"]:
        return {"status": "evaluated", **result, "unit": "not_run", "differential": "not_run",
                "manual_review": True, "reason": "Target syntax invalid."}
    if case.unsupported:
        return {"status": "evaluated", **result, "unit": "unsupported", "differential": "unsupported",
                "manual_review": True, "reason": case.unsupported}
    evidence = run_checks(case, files)
    return {"status": "infrastructure_error" if evidence["infrastructure_error"] else "evaluated", **result,
            **evidence, "manual_review": evidence["unit"] != "pass" or evidence["differential"] != "pass"}


def repository_inputs(case):
    snapshot = ingest_files([SourceFile(path=key, content=value) for key, value in case.source.items()])
    analysis = analyze_snapshot(sha256(case.id.encode()).hexdigest()[:32], snapshot)
    return snapshot, analysis, create_plan(analysis)
