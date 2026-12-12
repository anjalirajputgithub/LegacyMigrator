"""HTTP entry point for the single-file migration workflow."""

import logging
import sqlite3
from time import monotonic

from fastapi import APIRouter, HTTPException

from app.agent.graph import run_migration
from app.analyzer.validation import SyntaxCheckUnavailable, check_syntax, migration_findings
from app.characterization.service import characterize
from app.diagnostics import safe_diagnostic
from app.metrics import record_migration
from app.models.schemas import MigrateRequest, MigrateResponse
from app.sandbox.verify import skipped_verification

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/migrate", response_model=MigrateResponse)
def migrate(request: MigrateRequest) -> MigrateResponse:
    start = monotonic()
    try:
        findings = migration_findings(request.code, request.language)
    except RuntimeError:
        raise HTTPException(503, "Static analysis could not evaluate the source.") from None

    dataset = (
        characterize(request.code, request.language, request.characterization)
        if request.characterization is not None else None
    )
    if not findings:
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

    result = run_migration(request.code, request.language, findings, repo_id=request.repo_id, tests=request.tests)
    response = MigrateResponse(
        language=request.language, original_code=request.code, characterization=dataset, **result,
        verified=result["verification"]["status"] == "verified",
        migration_duration_s=round(monotonic() - start, 4),
    )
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
