"""Replay immutable original observations using complete repository snapshots."""

from dataclasses import dataclass
import json
from pathlib import PurePosixPath
import re
from time import monotonic

import networkx as nx

from app.execution import checkpoint
from app.characterization.discovery import discover
from app.characterization.executor import Capture, _harness, candidate_runtime, capture_result
from app.characterization.models import Dataset, Options
from app.characterization.service import characterize
from app.differential.counterexamples import select
from app.differential.reference import Reference, prepare_reference
from app.differential.service import verify_candidate
from app.differential.models import Settings
from app.repository.ingestion import Snapshot, contains_secret
from app.repository.models import Verification
from app.repository.planner import graph_for
from app.repository.scanner import parse, text, walk
from app.sandbox.docker_runner import get_sandbox

_MAX_ENTRIES = 4
_ALLOWED_CHARACTERIZATION_STDLIB = {"math", "random", "time", "__future__", "path", "util", "assert"}


def redact(value):
    if isinstance(value, str):
        return "[redacted]" if contains_secret(value) else value
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, dict):
        return {redact(key): redact(item) for key, item in value.items()}
    return value


def _entry(path, runtime):
    if runtime == "node":
        return path
    parts = list(PurePosixPath(path).with_suffix("").parts)
    module_root = "src" if len(parts) > 1 and parts[0] == "src" else ""
    if module_root:
        parts = parts[1:]
    if parts[-1] == "__init__":
        parts.pop()
    if not parts or not all(re.fullmatch(r"[A-Za-z_]\w*", part) for part in parts):
        return None
    return [module_root, ".".join(parts)]


class RepositoryExecutor:
    def __init__(self, files, path, sandbox=None, *, target=False):
        self.files = files
        self.path = path
        self.sandbox = sandbox
        self.target = target
        self.infrastructure_errors = 0

    def run(self, runtime, source, case, timeout_s):
        checkpoint()
        if not runtime.enabled:
            return Capture("unsupported", detail="Legacy Python execution is disabled.")
        entry = _entry(self.path, runtime.id)
        if not entry:
            return Capture("unsupported", detail="Unsupported Python module binding for this path.")
        request = json.dumps({
            "repository_entry": entry, "function": case.function,
            "arguments": case.arguments, "target": self.target,
        }, ensure_ascii=False, allow_nan=False)
        try:
            result = (self.sandbox or get_sandbox()).run_repository(
                runtime.id, self.files, timeout_s, harness=_harness(runtime.id), request=request,
            )
        except (OSError, ValueError):
            self.infrastructure_errors += 1
            return Capture("infrastructure_error", detail="Repository runtime could not start.")
        capture = capture_result(result, runtime)
        self.infrastructure_errors += int(capture.status == "infrastructure_error")
        return capture


@dataclass(frozen=True)
class Oracle:
    source_sha256: str
    references: tuple[tuple[str, Reference], ...]
    issues: tuple[str, ...]
    infrastructure_errors: int = 0
    datasets: tuple[tuple[str, Dataset], ...] = ()


def _discovery(source, file, edges):
    syntax = parse(source, file.language)
    imports = {edge.line for edge in edges if edge.status in {"local", "stdlib"}}
    bindings = {name for edge in edges if edge.status in {"local", "stdlib"} for name in edge.bindings if name != "*"}
    ignored = []
    direct_exports = {}
    for node in syntax.named_children:
        if node.type in {"import_statement", "import_from_statement"} and node.start_point[0] + 1 in imports:
            ignored.append(node.start_byte)
        if file.language != "javascript":
            continue
        if node.type in {"lexical_declaration", "variable_declaration"}:
            declarations = [child for child in node.named_children if child.type == "variable_declarator"]
            if declarations and all(
                child.child_by_field_name("value") and
                child.child_by_field_name("value").type == "call_expression" and
                text(child.child_by_field_name("value").child_by_field_name("function")) == "require"
                and child.start_point[0] + 1 in imports for child in declarations
            ):
                ignored.append(node.start_byte)
        if node.type == "expression_statement" and node.named_children:
            expr = node.named_children[0]
            left = re.sub(r"\s+", "", text(expr.child_by_field_name("left")))
            if expr.type == "assignment_expression" and re.fullmatch(r"(module\.exports|exports)(\.[$\w]+)?", left):
                ignored.append(node.start_byte)
                value = expr.child_by_field_name("right")
                if value and value.type in {"function_expression", "arrow_function"} and left != "module.exports":
                    direct_exports[node.start_byte] = left.rsplit(".", 1)[-1]

    functions, issues, truncated = discover(
        source, file.language, 8, repository_bindings=bindings, repository_nodes=ignored, repository=True,
        repository_exports=direct_exports,
    )
    if file.language == "javascript":
        functions = [function for function in functions if file.module_format in {"esm", "commonjs"} and function.name in file.exports]
        if not functions:
            issues.append("No supported named Node exports were found for characterization.")
    return functions, issues, truncated


def _unsupported_dependencies(paths, analysis, *, characterization):
    for edge in analysis.dependencies:
        if edge.source not in paths:
            continue
        if edge.status in {"external", "unresolved", "dynamic"} or "*" in edge.bindings:
            yield edge
        elif characterization and edge.status == "stdlib" and edge.reference.removeprefix("node:") not in _ALLOWED_CHARACTERIZATION_STDLIB:
            yield edge


def capture_original(snapshot: Snapshot, analysis, plan, options, deadline) -> Oracle:
    if not options.automatic_characterization or not options.differential_verification:
        return Oracle(snapshot.source_sha256, (), ())
    graph = graph_for(analysis)
    files = {file.path: file for file in analysis.files}
    paths = [path for path in plan.affected_files if path in graph and files[path].kind in {"source", "package"}]
    paths.sort(key=lambda path: (-len(nx.descendants(graph, path)), path))
    remaining = options.max_differential_cases
    references, issues, datasets = [], [], []
    infrastructure = 0
    if len(paths) > _MAX_ENTRIES:
        issues.append("Dependency-aware characterization selected at most four entry files.")
    paths = paths[:_MAX_ENTRIES]
    for index, path in enumerate(paths):
        if remaining <= 0 or deadline - monotonic() <= 1:
            issues.append("Original case or execution budget expired.")
            break
        file = files[path]
        closure = {path, *nx.descendants(graph, path)}
        if any(_unsupported_dependencies(closure, analysis, characterization=True)):
            issues.append(f"{path} needs unsupported, dynamic, or unavailable dependencies.")
            continue
        source = snapshot.files[path].decode("utf-8")
        direct_edges = [edge for edge in analysis.dependencies if edge.source == path]
        discovered = _discovery(source, file, direct_edges)
        slots = max(1, remaining // (len(paths) - index))
        settings = Options(max_total_cases=slots, max_cases_per_function=min(8, slots),
                           max_duration_s=min(60, deadline - monotonic()), max_functions=8)
        checkpoint("characterization_entrypoint", path=path)
        executor = RepositoryExecutor(snapshot.files, path)
        data = characterize(source, file.language, settings, executor=executor, discovered=discovered, persist=False)
        datasets.append((path, data))
        infrastructure += executor.infrastructure_errors
        if executor.infrastructure_errors:
            issues.extend(f"{path}: {issue}" for issue in data.issues)
            break
        remaining -= data.generated_cases
        if data.status != "completed":
            issues.append(f"{path} original characterization: {data.status}.")
        issues.extend(f"{path}: {issue}" for issue in data.issues)
        if not data.captured_cases:
            continue
        reference = prepare_reference(data, data.source_sha256, file.language, "captured",
                                      Settings(max_cases=slots, max_sandbox_s=options.max_execution_s))
        references.append((path, reference))
    return Oracle(snapshot.source_sha256, tuple(references), tuple(issues), infrastructure, tuple(datasets))


def _entrypoint_examples(cases, settings):
    # Group before deduplication so identical mismatch shapes in different partitions
    # cannot suppress visible evidence. The coordinator filters prompts separately.
    return (*select(tuple(case for case in cases if case.partition == "visible"), settings),
            *select(tuple(case for case in cases if case.partition == "holdout"), settings))


def verify_repository(snapshot: Snapshot, candidate, analysis, plan, options, oracle, deadline) -> Verification:
    if oracle.source_sha256 != snapshot.source_sha256:
        raise ValueError("Repository behavior reference is stale.")
    start = monotonic()
    tests = {}
    entries = {}
    counterexamples = []
    issues = list(oracle.issues)
    graph = graph_for(analysis)
    changed = {path for path in candidate if candidate[path] != snapshot.files[path]}
    covered = set()
    infrastructure = oracle.infrastructure_errors
    comparisons = regressions = 0
    heldout_failed = False
    failing = False
    if options.repository_tests:
        for language in ("python", "javascript"):
            paths = [f.path for f in analysis.files if f.kind == "test" and f.language == language]
            if not paths:
                continue
            closure = set(paths).union(*(nx.descendants(graph, path) for path in paths))
            if any(_unsupported_dependencies(closure, analysis, characterization=False)):
                tests[language] = {"status": "unsupported", "paths": paths}
                issues.append(f"{language} tests have unresolved or unsupported dependencies.")
                continue
            if deadline <= monotonic():
                tests[language] = {"status": "skipped", "paths": paths}
                issues.append("Execution budget expired before repository tests.")
                continue
            checkpoint("repository_tests", language=language)
            try:
                run = get_sandbox().run_repository(candidate_runtime(language).id, candidate, deadline - monotonic())
            except (OSError, ValueError):
                tests[language] = {"status": "error", "paths": paths}
                issues.append(f"{language} repository test sandbox could not start.")
                infrastructure += 1
                continue
            tests[language] = redact({"status": run.status, "paths": paths, "tests_run": run.tests_run,
                "tests_failed": run.tests_failed, "output": run.output[-1600:], "duration_s": run.duration_s})
            if run.status == "passed" and run.tests_run:
                covered.update(closure)
            else:
                failing |= run.status == "failed" and bool(run.tests_failed)
                infrastructure += int(run.status == "error" and run.tests_run != 0)
                issues.append(f"{language} repository tests: {run.status}.")
    if options.differential_verification:
        for path, reference in oracle.references:
            checkpoint("differential_testing", path=path)
            result = verify_candidate(reference, candidate[path].decode("utf-8"), deadline=deadline,
                                      executor=RepositoryExecutor(candidate, path, target=True))
            entries[path] = redact(result.model_dump(mode="json", exclude={"counterexamples"}))
            dependencies = sorted(nx.descendants(graph, path))
            comparisons += result.matched_cases + result.mismatched_cases
            regressions += result.mismatched_cases
            infrastructure += result.infrastructure_errors
            heldout_failed |= result.holdout.status == "failed"
            if result.status == "equivalent_on_tested_inputs":
                covered.update((path, *dependencies))
            else:
                issues.append(f"{path} differential verification: {result.status}.")
            for case in _entrypoint_examples(result.cases, reference.settings):
                counterexamples.append(redact({"source_file": path, "dependencies": dependencies,
                                               **case.model_dump(mode="json")}))
    if changed and options.differential_verification and not comparisons:
        issues.append("No required repository differential comparisons executed.")
    if changed and any(_unsupported_dependencies(set(plan.affected_files), analysis, characterization=False)):
        issues.append("An affected module has unsupported dependencies. Review the plan warnings.")
    missing = changed - covered
    if missing:
        issues.append("Changed files without completed linked verification: " + ", ".join(sorted(missing)))
    passed_tests = sum(test.get("tests_run") or 0 for test in tests.values() if test["status"] == "passed")
    supported = bool(comparisons or passed_tests)
    if regressions:
        status = "regression_detected"
    elif infrastructure and not supported:
        status = "error"
    elif supported and not issues and not failing and not infrastructure:
        status = "verified_on_tested_behaviour"
    elif supported or failing:
        status = "partial"
    elif (options.repository_tests or options.differential_verification) and (changed or issues):
        status = "unsupported"
    else:
        status = "skipped"
    return Verification(status=status, tests=tests, entrypoints=entries, issues=tuple(dict.fromkeys(issues)),
                        comparisons=comparisons, regressions=regressions, heldout_failed=heldout_failed,
                        infrastructure_errors=infrastructure, covered_files=tuple(sorted(covered)), counterexamples=tuple(sorted(counterexamples, key=lambda case: case["partition"] != "visible")[:12]),
                        duration_s=round(monotonic() - start, 4))
