"""Sequential component staging and bounded repository repair."""

from dataclasses import dataclass
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import networkx as nx

from fastapi import HTTPException

from app.agent.experiment import experiment
from app.execution import checkpoint, current_control
from app.api.routes.migrate import RepositoryContext, execute_migration
from app.models.schemas import MigrateRequest
from app.rag.retrieve import index_files
from app.repository.ingestion import MAX_FILE_BYTES, MAX_TOTAL_BYTES, Snapshot, configured_limit, contains_secret, digest_files
from app.repository.models import FileOutcome, Report, Verification
from app.repository.planner import graph_for
from app.repository.scanner import dependencies, manifest_packages, scan_file
from app.repository.verification import capture_original, redact, verify_repository
from app.repository.workspace import ARTIFACT_NAMES, new_id, write_tree

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunOutput:
    candidate: dict[str, bytes]
    report: Report
    original_observations: dict


def build_context(path, original, active, analysis, plan, batch, maximum):
    graph = graph_for(analysis)
    neighbors = list(dict.fromkeys([
        *sorted(graph.successors(path)), *(name for name in batch.files if name != path),
        *sorted(graph.predecessors(path)),
    ]))
    result = f"Repository file: {path}. Component: {', '.join(batch.files)}.\n"
    for name in neighbors:
        status = "current migrated" if active[name] != original[name] else "original"
        relationship = ("dependency" if graph.has_edge(path, name) else
                        "dependent" if graph.has_edge(name, path) else "same component")
        file, _ = scan_file(name, active[name])
        exported = ", ".join(f"{symbol}{signature}" for symbol, signature in file.exports.items())[:500]
        snippet = active[name].decode("utf-8")[:1300]
        if contains_secret(snippet):
            continue
        result += f"\n{relationship} {name} ({status}). Exports: {exported}\n{snippet}\n"
        if len(result) >= maximum:
            break
    return result[:maximum]


def _interface_changes(file, old_edges, candidate, active):
    before, after = file.exports, candidate.exports
    changes = []
    if file.module_format in {"commonjs", "esm", "mixed"} and candidate.module_format != file.module_format:
        changes.append(f"Changed module export format from {file.module_format} to {candidate.module_format}.")
    return tuple([
        *changes,
        *(f"Removed public symbol {symbol}." for symbol in sorted(before.keys() - after.keys())),
        *(f"Changed signature of public symbol {symbol}." for symbol in sorted(before.keys() & after.keys())
          if before[symbol] != after[symbol]),
        *(f"New {edge.status} import {edge.reference}." for edge in active
          if edge.status in {"unresolved", "external", "dynamic"}
          and (edge.reference, edge.status) not in old_edges),
    ])


def _migrate_one(path, file, original, current, analysis, plan, batch, options, deadline, remaining, repo_id,
                 *, feedback="", initial_candidate=None):
    before = len(file.findings)
    clean_source = original[path].decode("utf-8")
    variant = experiment.get()
    semantic = "".join(f"Semantic review: {issue}\n" for issue in file.semantic_review)
    if variant and not variant.static_context:
        semantic = ""
    contract = "Preserve public names, parameter names, parameter types and defaults, and supported imports.\n"
    dependency_context = build_context(path, original, current, analysis, plan, batch, options.max_context_chars)
    prior = {(edge.reference, edge.status) for edge in analysis.dependencies if edge.source == path}

    def inspect_candidate(encoded):
        staged, root = scan_file(path, encoded)
        active = {**current, path: encoded}
        imports = dependencies(path, root, file.language, active, manifest_packages(active))
        return staged, tuple(redact(_interface_changes(file, prior, staged, imports)))

    def check_interface(code):
        return inspect_candidate(code.encode("utf-8"))[1]

    context = RepositoryContext(
        dependency_context=(semantic + contract + dependency_context)[:options.max_context_chars],
        deadline=deadline, max_attempts=options.max_candidate_attempts if options.auto_repair and initial_candidate is None else 1,
        max_llm_calls=remaining, force_migration=bool(file.semantic_review) or bool(feedback),
        rag_exclude=frozenset(name for name in current if current[name] != original[name]),
        repair_feedback=feedback, previous_candidate=current[path].decode("utf-8"), check_interface=check_interface,
    )
    try:
        seed = {"initial_candidate": initial_candidate} if initial_candidate is not None else {}
        response = execute_migration(MigrateRequest(code=clean_source, language=file.language, repo_id=repo_id),
                                     repository=context, **seed)
    except (HTTPException, OSError, RuntimeError, ValueError):
        return FileOutcome(path=path, status="infrastructure_error", detail="The migration service was unavailable.",
                           findings_before=before), None
    llm = response.llm_request_count
    base = dict(path=path, llm_requests=llm, syntax_valid=response.syntax_valid,
                reviewer_verdict=response.reviewer_verdict, findings_before=before, findings_after=response.findings_after,
                file_verification=response.verification.status, syntax_errors=tuple(redact(getattr(response, "syntax_errors", ()))),
                file_repair_attempts=getattr(response, "repair_count", 0))
    seeded_for_replay = (initial_candidate is not None and response.final_code == initial_candidate
                         and response.syntax_valid is True and not response.findings_after
                         and not response.infrastructure_failure)
    if response.migration_status != "completed" and not seeded_for_replay:
        status = "infrastructure_error" if response.infrastructure_failure else (
            "failed" if response.migration_status == "failed" else "needs_review"
        )
        interfaces = check_interface(response.final_code) if status == "needs_review" and response.syntax_valid else ()
        return FileOutcome(**base, status=status, detail=redact(response.failure_reason or "Candidate did not pass file checks."),
                           interface_changes=interfaces), None
    review_required = not variant or variant.critique
    if response.syntax_valid is not True or (review_required and response.reviewer_verdict != "approve"
                                             and not seeded_for_replay):
        return FileOutcome(**base, status="needs_review", detail="Candidate has incomplete static or reviewer evidence."), None
    if contains_secret(response.final_code):
        return FileOutcome(**base, status="needs_review", detail="Candidate was excluded by the sensitive-content filter."), None
    encoded = response.final_code.encode("utf-8")
    if (len(encoded) > configured_limit("MAX_FILE_BYTES", MAX_FILE_BYTES) or
            sum(map(len, current.values())) - len(current[path]) + len(encoded) > configured_limit("MAX_TOTAL_BYTES", MAX_TOTAL_BYTES)):
        return FileOutcome(**base, status="needs_review", detail="Candidate exceeds the configured repository byte limit."), None
    staged, interfaces = inspect_candidate(encoded)
    if interfaces:
        return FileOutcome(**base, status="needs_review", detail="Public interface or import compatibility requires review.",
                           interface_changes=interfaces), None
    if encoded == original[path]:
        return FileOutcome(**base, status="needs_review", detail="The planned migration made no file change."), None
    remaining = {finding.rule_id for finding in staged.findings}
    return FileOutcome(**base, status="migrated", detail=("Controlled seed staged for behavioural replay; model review pending." if seeded_for_replay else
                               "File checks passed; repository evidence is reported separately."),
                       remaining_findings=staged.findings,
                       resolved_findings=tuple(finding for finding in file.findings if finding.rule_id not in remaining)), encoded


def _repair_selection(verification, graph, changed, remaining):
    if not changed:
        return (), "", "No candidate passed file checks and staging."
    if verification.heldout_failed:
        return (), "", "Independent held-out verification failed."
    if verification.infrastructure_errors:
        return (), "", "Sandbox infrastructure prevented reliable verification."
    visible = [case for case in verification.counterexamples if case.get("partition") == "visible"]
    found = {path for case in visible for path in [case["source_file"], *case["dependencies"]] if path in changed}
    failed_tests = [test for test in verification.tests.values()
                    if test.get("status") == "failed" and test.get("tests_failed")]
    for result in failed_tests:
        for path in result.get("paths", ()):
            if path in graph:
                found.update(nx.descendants(graph, path) & changed)
    if not found:
        return (), "", "No visible regression or failed repository test was linked to a staged change."
    # Reject rather than truncate exact arguments or include holdout observations.
    job = {"visible_counterexamples": [], "failed_test_summaries": failed_tests[:2],
           "potentially_affected_files": sorted(found)[:3],
           "remaining_repository_repair_attempts": remaining,
           "previous_verification": {path: {"matched": fact["matched_cases"], "status": fact["status"]}
                                     for path, fact in verification.entrypoints.items()}}
    for item in visible[:4]:
        proposal = [*job["visible_counterexamples"], item]
        if len(json.dumps({**job, "visible_counterexamples": proposal}, ensure_ascii=True)) <= 6500:
            job["visible_counterexamples"] = proposal
    if not (job["visible_counterexamples"] or failed_tests):
        return (), "", "Exact regression evidence exceeded the bounded repair prompt."
    encoded = json.dumps(job, ensure_ascii=True)
    if len(encoded) > 6500:
        return (), "", "Repair feedback exceeded the bounded repair prompt."
    return tuple(sorted(found)[:3]), encoded, ""


def migrate_snapshot(snapshot: Snapshot, analysis, plan, options, *, controlled_seed=None) -> RunOutput:
    if controlled_seed is not None and controlled_seed[0] not in plan.migration_files:
        raise ValueError("The controlled seed must target a planned source file.")
    variant = experiment.get()
    calls_per_edit = 1 if variant and not variant.critique else 2
    start = monotonic()
    deadline = start + options.max_execution_s
    if control := current_control():
        deadline = min(deadline, control.deadline)
    original = snapshot.files
    active = dict(original)
    by_path = {file.path: file for file in analysis.files}
    outcomes = {file.path: FileOutcome(path=file.path, status="unchanged", detail="No planned edit.",
                findings_before=len(file.findings), findings_after=len(file.findings), remaining_findings=file.findings)
                for file in analysis.files}
    blocked = set()
    llm = count = file_repairs = 0
    repairs = []
    limitations = [
        "Static resolution is conservative. Repository comparisons cover captured inputs and observable outputs only.",
        "Test files and manifests remain unchanged. No external packages are installed into the sandbox.",
    ]
    graph = graph_for(analysis)
    repo_id = None
    if options.use_rag and plan.migration_files:
        checkpoint("indexing")
        try:
            repo_id = f"repository-{analysis.repository_id}-{snapshot.source_sha256}"
            index_files(repo_id, {path: data.decode("utf-8") for path, data in original.items()
                                  if by_path[path].language and by_path[path].kind in {"source", "package"}})
        except Exception:
            repo_id = None
            limitations.append("Semantic indexing was unavailable. Static dependency context was used.")
    checkpoint("original_behavior")
    oracle = capture_original(snapshot, analysis, plan, options, deadline) if plan.migration_files else capture_original(
        snapshot, analysis, plan, options.model_copy(update={"automatic_characterization": False}), deadline)
    with TemporaryDirectory(prefix="legacymigrator-repository-") as temporary:
        area = Path(temporary)
        write_tree(area / "original", original)
        write_tree(area / "candidate", active)
        for batch in plan.batches:
            checkpoint("batch", batch=batch.id)
            if blocked.intersection(batch.depends_on):
                blocked.add(batch.id)
                for path in batch.migrate:
                    outcomes[path] = outcomes[path].model_copy(update={"status": "blocked", "detail": "A required dependency batch did not complete."})
                continue
            if not batch.migrate:
                continue
            if count + len(batch.migrate) > options.max_files or llm >= options.max_llm_requests or monotonic() >= deadline:
                blocked.add(batch.id)
                for path in batch.migrate:
                    outcomes[path] = outcomes[path].model_copy(update={"status": "blocked", "detail": "The repository budget was exhausted."})
                continue
            staged = dict(active)
            accepted = True
            for path in batch.migrate:
                if not accepted or llm >= options.max_llm_requests or monotonic() >= deadline:
                    outcomes[path] = outcomes[path].model_copy(update={"status": "blocked", "detail": "The batch could not finish within its checks or budget."})
                    accepted = False
                    continue
                if not by_path[path].syntax_valid:
                    outcomes[path] = outcomes[path].model_copy(update={"status": "unsupported",
                        "detail": "Original source could not be structurally parsed."})
                    accepted = False
                    continue
                checkpoint("file", path=path, batch=batch.id)
                count += 1
                outcome, content = _migrate_one(path, by_path[path], original, staged, analysis, plan, batch, options,
                                                deadline, options.max_llm_requests - llm, repo_id,
                                                **({"initial_candidate": controlled_seed[1]}
                                                   if controlled_seed and controlled_seed[0] == path else {}))
                file_repairs += outcome.file_repair_attempts
                outcomes[path] = outcome if content is not None else outcome.model_copy(
                    update={"remaining_findings": by_path[path].findings})
                llm += outcome.llm_requests
                if content is None:
                    accepted = False
                else:
                    staged[path] = content
            if accepted:
                active = staged
                write_tree(area / "candidate", {path: active[path] for path in batch.migrate})
            else:
                blocked.add(batch.id)
                for path in batch.migrate:
                    if outcomes[path].status == "migrated":
                        outcomes[path] = outcomes[path].model_copy(update={
                            "status": "needs_review", "detail": "A coordinated batch failed; staged edits were discarded.",
                            "resolved_findings": (), "remaining_findings": by_path[path].findings,
                        })
        checkpoint("verification")
        if plan.migration_files and active == original:
            verification = Verification(status="skipped", issues=(*oracle.issues,
                "No candidate passed file checks and staging. Candidate replay was skipped."),
                infrastructure_errors=getattr(oracle, "infrastructure_errors", 0))
        else:
            verification = verify_repository(snapshot, active, analysis, plan, options, oracle, deadline)
        if verification.regressions:
            checkpoint("regression", mismatches=verification.regressions)
        repair_candidate, repair_verification = active, verification
        repair_results = {}
        counterexamples_enabled = not variant or variant.counterexample_repair
        repair_limit = options.max_repository_repairs if options.auto_repair and counterexamples_enabled else 0
        repair_stop = ("Counterexample-driven repair disabled for the benchmark." if not counterexamples_enabled else
                       "Automatic repository repair is disabled." if not options.auto_repair else
                       "The repository repair budget is zero." if not repair_limit else
                       "The repository repair attempt budget was exhausted.")
        for attempt in range(repair_limit):
            if repair_verification.status == "verified_on_tested_behaviour":
                repair_stop = "Repository verification passed."
                break
            changed = {path for path in repair_candidate if repair_candidate[path] != original[path]}
            paths, evidence, reason = _repair_selection(repair_verification, graph, changed, repair_limit - attempt)
            if not paths:
                repair_stop = reason
                break
            if monotonic() >= deadline:
                repair_stop = "The shared execution deadline expired before repair."
                break
            if options.max_llm_requests - llm < calls_per_edit:
                repair_stop = "The remaining model budget could not support a proposal and review."
                break
            # Include a whole changed SCC when any of its members is selected.
            selected = [batch for batch in plan.batches if set(batch.files).intersection(paths)]
            cohort = tuple(path for batch in selected for path in batch.migrate if path in changed)
            if len(cohort) > 3:
                repair_stop = "An affected component exceeds the three-file staged repair limit."
                break
            checkpoint("repair", attempt=attempt + 1, files=cohort)
            stage, staged_results = dict(repair_candidate), {}
            for batch in selected:
                for path in batch.migrate:
                    if path not in cohort or monotonic() >= deadline or options.max_llm_requests - llm < calls_per_edit:
                        continue
                    checkpoint("repair_file", path=path, batch=batch.id)
                    try_result, output = _migrate_one(path, by_path[path], original, stage, analysis, plan, batch,
                                                       options, deadline, options.max_llm_requests - llm, repo_id,
                                                       feedback=evidence)
                    staged_results[path] = try_result
                    llm += try_result.llm_requests
                    file_repairs += try_result.file_repair_attempts
                    if output is not None:
                        stage[path] = output
            before_verification = repair_verification
            outcome = "discarded"
            retry = None
            if len(staged_results) == len(cohort) and all(item.status == "migrated" for item in staged_results.values()):
                checkpoint("repair_verification", attempt=attempt + 1)
                retry = verify_repository(snapshot, stage, analysis, plan, options, oracle, deadline)
                repair_results.update(staged_results)
                if retry.status == "verified_on_tested_behaviour":
                    outcome = "accepted"
                    active, verification = stage, retry
                    outcomes.update(repair_results)
                    write_tree(area / "candidate", {path: stage[path] for path in repair_results})
            if not staged_results:
                repair_stop = "The shared execution deadline expired before a file repair began."
                break
            repairs.append({
                "attempt": attempt + 1, "files": cohort, "status": outcome,
                "before_verification": before_verification.model_dump(mode="json"),
                "file_evidence": [item.model_dump(mode="json") for item in staged_results.values()],
                "verification": retry.model_dump(mode="json") if retry is not None else None,
            })
            if outcome == "accepted":
                repair_stop = "Repaired candidate passed repository verification."
                break
            if retry is None:
                failures = (f"{item.path}: {item.detail}" for item in staged_results.values() if item.status != "migrated")
                repair_stop = "Repair stage did not pass all file checks or could not finish within budget."
                repair_stop += "".join(f" {failure}" for failure in failures)
                break
            if retry.heldout_failed or retry.infrastructure_errors:
                repair_stop = ("The repaired candidate failed independent held-out verification." if retry.heldout_failed
                               else "Sandbox infrastructure interrupted verification of the repaired candidate.")
                break
            # Use the latest evaluated repair in the next prompt without publishing it.
            repair_candidate, repair_verification = stage, retry
    checkpoint("final_verification", outcome=verification.status)
    modified = tuple(sorted(path for path in active if original[path] != active[path]))
    seed_unreviewed = bool(controlled_seed and outcomes[controlled_seed[0]].reviewer_verdict != "approve")
    unfinished = seed_unreviewed or any(outcomes[path].status != "migrated" for path in plan.migration_files)
    if not plan.migration_files:
        status = "no_changes"
    elif not unfinished and (verification.status == "verified_on_tested_behaviour" or (
        options.verification_policy == "available" and verification.status == "skipped"
    )):
        status = "completed"
    elif not modified and any(item.status == "failed" for item in outcomes.values()):
        status = "failed"
    elif seed_unreviewed:
        status = "needs_review"
    elif unfinished and modified:
        status = "partial"
    else:
        status = "needs_review"
    if unfinished and verification.status == "verified_on_tested_behaviour":
        verification = verification.model_copy(update={
            "status": "partial", "issues": (*verification.issues, "One or more required migrations were incomplete."),
        })
    for path in modified:
        scope = ("linked_test_or_characterized_entrypoint" if path in verification.covered_files else "unverified")
        outcomes[path] = outcomes[path].model_copy(update={"file_verification": scope})
    datasets = getattr(oracle, "datasets", ()) or tuple((path, ref.dataset) for path, ref in oracle.references)
    char_counts = {
        "discovered_entrypoints": sum(len(data.functions) for _, data in datasets),
        "characterized_entrypoints": sum(len({case.function for case in data.cases if case.status == "captured"})
                                        for _, data in datasets),
        "generated_cases": sum(data.generated_cases for _, data in datasets),
        "captured_original_cases": sum(data.captured_cases for _, data in datasets),
        "unsupported_original_cases": sum(case.status == "unsupported" for _, data in datasets for case in data.cases),
        "not_run_original_cases": sum(case.status == "not_run" for _, data in datasets for case in data.cases),
        "original_execution_errors": sum(data.execution_errors for _, data in datasets),
    }
    comparison_counts = {field: sum(entry.get(field, 0) for entry in verification.entrypoints.values())
                         for field in ("eligible_cases", "executed_cases", "matched_cases", "mismatched_cases",
                                       "unsupported_cases", "skipped_cases", "nondeterministic_cases",
                                       "timeout_cases", "error_cases")}
    comparison_counts["infrastructure_errors"] = verification.infrastructure_errors
    if not verification.entrypoints and verification.status == "skipped":
        comparison_counts["eligible_cases"] = sum(len(ref.eligible_ids) for _, ref in oracle.references)
        comparison_counts["skipped_cases"] = comparison_counts["eligible_cases"]
    unfinished_details = [f"{path}: {outcomes[path].detail}" for path in plan.migration_files
                          if outcomes[path].status != "migrated"]
    if seed_unreviewed:
        unfinished_details.append("The controlled seed did not receive approved model review.")
    if status == "no_changes":
        termination = "No files required migration."
    elif status == "completed":
        termination = "All planned edits passed under the selected verification policy."
    elif unfinished_details:
        termination = " ".join(unfinished_details)
    else:
        termination = " ".join(verification.issues) or repair_stop
    report = Report(
        repository_id=analysis.repository_id, run_id=new_id(), source_sha256=snapshot.source_sha256,
        candidate_sha256=digest_files(active), status=status, analysis=analysis, plan=plan,
        files=tuple(outcomes[path] for path in sorted(outcomes)), modified_files=modified,
        unchanged_files=tuple(sorted(set(active) - set(modified))), verification=verification,
        repair_history=tuple(repairs), limitations=tuple(limitations), duration_s=round(monotonic() - start, 4),
        llm_requests=llm, artifacts={name: new_id() for name in ARTIFACT_NAMES},
        characterization_counts=char_counts, comparison_counts=comparison_counts, file_repair_attempts=file_repairs,
        repository_repair_attempts=len(repairs), remaining_repair_budget=repair_limit - len(repairs),
        termination_reason=termination, repair_stop_reason=repair_stop,
        proposal_origin="controlled_seed" if controlled_seed else "autonomous",
    )
    return RunOutput(active, report, redact({"source_sha256": oracle.source_sha256, "issues": oracle.issues,
        "entrypoint_dependencies": {path: sorted(nx.descendants(graph, path)) for path, _ in datasets},
        "entrypoints": {path: data.model_dump(mode="json") for path, data in datasets}}))
