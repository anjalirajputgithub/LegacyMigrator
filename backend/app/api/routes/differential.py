import logging
import sqlite3
from time import monotonic

from fastapi import APIRouter, HTTPException

from app.differential.models import Report, Settings
from app.differential.reference import InvalidReference, ReferenceUnavailable, StaleReference, resolve_reference
from app.differential.service import verify_candidate
from app.metrics import record_differential
from app.models.schemas import DifferentialRequest

router = APIRouter()
logger = logging.getLogger(__name__)


def reference_or_error(*args, **kwargs):
    try:
        return resolve_reference(*args, **kwargs)
    except StaleReference as error:
        raise HTTPException(409, str(error)) from None
    except ReferenceUnavailable as error:
        raise HTTPException(404, str(error)) from None
    except InvalidReference as error:
        raise HTTPException(422, str(error)) from None


@router.post("/verify/differential", response_model=Report)
def differential(request: DifferentialRequest) -> Report:
    settings = Settings.model_validate(request.model_dump(include=set(Settings.model_fields)))
    deadline = monotonic() + settings.max_sandbox_s
    reference = reference_or_error(
        request.original_code, request.source_sha256, request.language, settings,
        request.characterization, request.dataset, deadline,
    )
    report = verify_candidate(reference, request.migrated_code, deadline=deadline)
    try:
        generated = reference.dataset.generated_cases if reference.provenance == "captured" else 0
        model_calls = reference.dataset.llm_input_requests if reference.provenance == "captured" else 0
        record_differential(report, "standalone", generated, llm_calls=model_calls)
    except (OSError, sqlite3.Error):
        logger.warning("Could not record standalone differential metrics.")
    return report
