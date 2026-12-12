"""Replay identical inputs and separate confirmed regressions from missing evidence."""

from collections import Counter
from time import monotonic

from app.characterization.executor import DockerExecutor, candidate_runtime
from app.characterization.models import Input, source_hash
from app.differential.comparator import compare
from app.differential.counterexamples import select
from app.differential.models import CaseResult, Difference, Holdout, Report
from app.differential.reference import Reference

_LIMITATIONS = (
    "Verification applies only to successfully compared inputs and supported observations.",
    "Statement and branch coverage, external side effects, and general equivalence are unavailable.",
    "The Docker harness is not tamper-proof against intentionally malicious source.",
)


def _observe(executor, runtime, code, case, policy, deadline):
    started = monotonic()
    argument = Input(function=case.function, arguments=case.arguments, strategy=case.strategy)
    first = None
    executed = False
    for _ in range(2):
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {"status": "timeout" if executed else "skipped", "executed": executed,
                    "duration_s": round(monotonic() - started, 4), "detail": "Sandbox budget expired."}
        capture = executor.run(runtime, code, argument, remaining)
        executed |= capture.status != "infrastructure_error"
        detail = {
            "infrastructure_error": "Candidate sandbox infrastructure failed.",
            "error": "Candidate execution did not yield a valid observation.",
            "unsupported": "Candidate behavior is outside the supported serialization protocol.",
            "timeout": "Candidate execution timed out.",
        }.get(capture.status)
        outcome = {"executed": executed, "candidate_exit_code": capture.exit_code,
                   "duration_s": round(monotonic() - started, 4)}
        if detail or (capture.status == "observed" and capture.observation is None):
            status = capture.status if capture.status in ("unsupported", "timeout") else "error"
            return {**outcome, "status": status, "infrastructure_error": capture.status == "infrastructure_error",
                    "detail": capture.detail or detail or "Candidate observation was missing."}
        signature = (capture.status, capture.exit_code, capture.observation)
        if first is not None and first != signature:
            return {**outcome, "status": "nondeterministic", "detail": "Repeated candidate observations differ."}
        first = signature

    if capture.status == "missing_entrypoint":
        difference = Difference(category="missing_entrypoint", path="$", detail="The original function binding is missing.")
    elif capture.status == "exited" or capture.exit_code != case.exit_code:
        difference = Difference(category="exit_behavior_mismatch", path="$exit",
                                detail="The candidate's exit behavior differs from the original.")
    else:
        difference = compare(case.expected, capture.observation, policy)
    return {**outcome, "status": "mismatched" if difference else "matched", "difference": difference,
            "actual": capture.observation}


def verify_candidate(reference: Reference, code: str, *, deadline: float | None = None, executor=None) -> Report:
    start = monotonic()
    settings, dataset = reference.settings, reference.dataset
    deadline = min(deadline if deadline is not None else float("inf"), start + settings.max_sandbox_s)
    runtime = candidate_runtime(dataset.language)
    executor = DockerExecutor() if executor is None else executor
    results = []
    infrastructure_stopped = False
    for case in dataset.cases:
        partition = "excluded"
        if case.id not in reference.eligible_ids:
            status = {"nondeterministic": "nondeterministic", "unsupported": "unsupported",
                      "timeout": "timeout", "error": "error"}.get(case.status, "skipped")
            outcome = {"status": status, "detail": case.detail}
        else:
            partition = "holdout" if case.id in reference.holdout_ids else "visible"
            if case.id not in reference.selected_ids:
                outcome = {"status": "skipped", "detail": "Case limit excluded this input."}
            elif infrastructure_stopped:
                outcome = {"status": "skipped", "detail": "The candidate sandbox was unavailable."}
            else:
                outcome = _observe(executor, runtime, code, case, settings.comparison_policy, deadline)
                infrastructure_stopped |= outcome.get("infrastructure_error", False)
        results.append(CaseResult(
            case_id=case.id, function=case.function, arguments=case.arguments, partition=partition,
            expected=case.expected, original_exit_code=case.exit_code, **outcome,
        ))

    counts = Counter(case.status for case in results)
    held = Counter(case.status for case in results if case.partition == "holdout")
    checked = counts["matched"] + counts["mismatched"]
    eligible = len(reference.eligible_ids)
    if counts["mismatched"]:
        status = "regression_detected"
    elif not eligible:
        status = "error" if dataset.status == "error" else "unsupported"
    elif not checked and (counts["error"] or counts["timeout"]):
        status = "error"
    elif dataset.status == "completed" and checked == len(results) and checked > 0:
        status = "equivalent_on_tested_inputs"
    else:
        status = "partial"

    planned = len(reference.holdout_ids)
    held_status = ("unavailable" if not planned else "failed" if held["mismatched"]
                   else "passed" if held["matched"] == planned else "incomplete")
    limitations = list(_LIMITATIONS)
    if not planned:
        limitations.append("Independent holdout verification was unavailable for these cases.")
    if dataset.unsupported_functions:
        limitations.append("The characterization excluded one or more unsupported functions.")
    if dataset.discovery_truncated:
        limitations.append("Function discovery reached its configured limit.")
    if reference.provenance == "external_dataset":
        limitations.append("Original expectations came from an externally supplied, untrusted dataset.")
    cases = tuple(results)
    return Report(
        status=status, provenance=reference.provenance, dataset_id=dataset.dataset_id,
        source_sha256=dataset.source_sha256, migrated_sha256=source_hash(code),
        policy=settings.comparison_policy, total_cases=len(cases), eligible_cases=eligible,
        executed_cases=sum(case.executed for case in cases), matched_cases=counts["matched"],
        mismatched_cases=counts["mismatched"], unsupported_cases=counts["unsupported"],
        nondeterministic_cases=counts["nondeterministic"], timeout_cases=counts["timeout"],
        error_cases=counts["error"], infrastructure_errors=sum(case.infrastructure_error for case in cases),
        skipped_cases=counts["skipped"], match_rate=counts["matched"] / checked if checked else None,
        verified_case_fraction=checked / eligible if eligible else None,
        holdout=Holdout(available=bool(planned), planned=planned, matched=held["matched"],
                        mismatched=held["mismatched"], status=held_status),
        duration_s=round(monotonic() - start, 4), cases=cases,
        limitations=tuple(limitations), counterexamples=select(cases, settings),
    )
