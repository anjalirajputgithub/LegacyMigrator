"""HTTP entry point for the single-file migration workflow."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
import sqlite3
from time import monotonic

from fastapi import APIRouter, HTTPException

from app.agent.graph import run_migration
from app.agent.state import AttemptEvidence
from app.analyzer.validation import SyntaxCheckUnavailable, check_syntax, migration_findings
from app.characterization.service import characterize
from app.diagnostics import safe_diagnostic
from app.api.routes.differential import reference_or_error
from app.differential.models import Report
from app.metrics import record_differential, record_migration
from app.models.schemas import MigrateRequest, MigrateResponse, MigrationEvidence
from app.sandbox.verify import skipped_verification

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/migrate", response_model=MigrateResponse)
def migrate(request: MigrateRequest) -> MigrateResponse:
    return execute_migration(request)


@dataclass(frozen=True)
class RepositoryContext:
    dependency_context: str
    deadline: float
    max_attempts: int
    max_llm_calls: int
    force_migration: bool = False
    rag_exclude: frozenset[str] = frozenset()
    repair_feedback: str = ""
    previous_candidate: str = ""
    check_interface: Callable[[str], tuple[str, ...]] | None = None


def execute_migration(request: MigrateRequest, *, initial_candidate: str | None = None,
                      on_attempt: Callable[[AttemptEvidence], None] | None = None,
                      repository: RepositoryContext | None = None) -> MigrateResponse:
    """Use the HTTP migration flow with optional process-local diagnostics for developer demos."""
    if (initial_candidate is not None or on_attempt is not None) and request.differential_verification is None and repository is None:
        raise ValueError("Developer attempt tracing requires differential verification.")
    start = monotonic()
    try:
        findings = migration_findings(request.code, request.language)
    except RuntimeError:
        raise HTTPException(503, "Static analysis could not evaluate the source.") from None

    reference = None
    if request.differential_verification is not None:
        settings = request.differential_verification
        deadline = start + settings.max_sandbox_s
        reference = reference_or_error(
            request.code, None, request.language, settings, request.characterization, None, deadline, reserve_llm=True,
        )
        dataset = reference.dataset
    else:
        dataset = characterize(request.code, request.language, request.characterization) if request.characterization else None
    if not findings and reference is None and not (repository and repository.force_migration):
        try:
            errors = [safe_diagnostic(error, 400) for error in check_syntax(request.code, request.language)]
            syntax_valid = not errors
        except SyntaxCheckUnavailable as error:
            errors, syntax_valid = [str(error)], None
        explanation = "No legacy patterns detected." if syntax_valid else "The original source could not be validated."
        return MigrateResponse(
            language=request.language, original_code=request.code, final_code=request.code,
            explanation=explanation, findings_fixed=0, findings_before=0, findings_after=0,
            revisions=0, syntax_valid=syntax_valid, syntax_errors=errors,
            migration_status="no_changes" if syntax_valid else "failed",
            failure_reason=None if syntax_valid else explanation,
            verification=skipped_verification("No migration was attempted."),
            migration_duration_s=round(monotonic() - start, 4),
            characterization=dataset,
        )

    options = {}
    if reference:
        options.update(reference=reference, sandbox_deadline=deadline,
                       initial_llm_calls=dataset.llm_input_requests if reference.provenance == "captured" else 0)
    if repository:
        options.update(dependency_context=repository.dependency_context, sandbox_deadline=repository.deadline,
                       max_candidate_attempts=repository.max_attempts, max_llm_calls=repository.max_llm_calls,
                       rag_exclude=repository.rag_exclude, repository_repair=repository.repair_feedback,
                       previous_repository_candidate=repository.previous_candidate,
                       check_repository_interface=repository.check_interface)
    if initial_candidate is not None:
        options["initial_candidate"] = initial_candidate
    if on_attempt is not None:
        options["on_attempt"] = on_attempt
    result = run_migration(request.code, request.language, findings, repo_id=request.repo_id, tests=request.tests, **options)
    resolved = result.pop("resolved_findings", [])
    duration = round(monotonic() - start, 4)
    report: Report | None = result.get("differential")
    unit_status = result["verification"]["status"]
    verified = unit_status == "verified"
    evidence = None
    if report is not None:
        verified = (result["migration_status"] == "completed"
                    and report.status == "equivalent_on_tested_inputs" and unit_status in {"verified", "skipped"})
        evidence = MigrationEvidence(
            source_sha256=report.source_sha256, migrated_sha256=report.migrated_sha256,
            original_findings=findings, resolved_findings=resolved, remaining_findings=result["remaining_findings"],
            introduced_findings=result["introduced_findings"], syntax_valid=result["syntax_valid"],
            reviewer_verdict=result["reviewer_verdict"], unit_test_status=unit_status,
            characterization_status=dataset.status, characterization_id=dataset.dataset_id,
            characterization_cases=dataset.generated_cases, differential_status=report.status,
            match_rate=report.match_rate, holdout_status=(
                "failed" if any(attempt.holdout_status == "failed" for attempt in result["repair_history"])
                else report.holdout.status
            ),
            remaining_counterexamples=len(report.counterexamples), candidate_attempts=result["attempt_count"],
            repair_attempts=result["repair_count"], llm_request_count=result["llm_request_count"],
            duration_s=duration, limitations=report.limitations, final_decision=result["migration_status"],
        )
    response = MigrateResponse(
        language=request.language, original_code=request.code, characterization=dataset, **result,
        verified=verified, evidence=evidence, resolved_findings=resolved, migration_duration_s=duration,
    )
    if report is not None:
        try:
            record_differential(report, "migration", dataset.generated_cases if reference.provenance == "captured" else 0,
                                history=response.repair_history, migration_duration_s=duration,
                                llm_calls=response.llm_request_count, decision=response.migration_status,
                                repair_count=response.repair_count)
        except (OSError, sqlite3.Error):
            logger.warning("Could not record differential migration metrics.")
    if repository is None:
        try:
            record_migration(
                request.language, request.repo_id, response.findings_fixed, response.revisions,
                response.verification.status, response.verification.tests_run,
                response.verification.tests_failed, response.verification.duration_s,
                findings_before=response.findings_before, findings_after=response.findings_after,
                migration_status=response.migration_status, reviewer_verdict=response.reviewer_verdict,
                first_attempt_verdict=response.first_attempt_verdict, attempts=response.attempt_count,
                repairs=response.repair_count, migration_duration_s=response.migration_duration_s,
                llm_request_count=response.llm_request_count,
            )
        except (OSError, sqlite3.Error):
            logger.warning("Migration completed but local metrics could not be recorded.")
    return response
