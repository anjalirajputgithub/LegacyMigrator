"""Synchronous, bounded local repository operations."""

from contextlib import contextmanager
import logging
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from app.metrics import record_repository
from app.repository.artifacts import render_artifacts
from app.repository.ingestion import MAX_ARCHIVE_BYTES, RepositoryInputError, configured_limit, ingest_files, ingest_zip
from app.repository.models import Analysis, MigrationRequest, Plan, PlanRequest, Report, RepositoryUpload
from app.repository.orchestrator import migrate_snapshot
from app.repository.planner import analyze_snapshot, create_plan
from app.repository.workspace import (
    WorkspaceMissing, artifact, load_report, load_snapshot, new_id, operation_lock, publish, save_snapshot,
)

router = APIRouter(prefix="/repositories")
logger = logging.getLogger(__name__)


@contextmanager
def _local_operation():
    if not operation_lock.acquire(blocking=False):
        raise HTTPException(409, "Another local repository operation is running.")
    try:
        yield
    except RepositoryInputError as error:
        raise HTTPException(422, str(error)) from None
    except WorkspaceMissing as error:
        raise HTTPException(404, str(error)) from None
    except OSError:
        raise HTTPException(503, "Local repository storage is unavailable.") from None
    finally:
        operation_lock.release()


def _analyze(snapshot) -> Analysis:
    analysis = analyze_snapshot(new_id(), snapshot)
    save_snapshot(snapshot, analysis)
    return analysis


@router.post("/analyze", response_model=Analysis)
def analyze(request: RepositoryUpload) -> Analysis:
    with _local_operation():
        return _analyze(ingest_files(request.files))


def _analyze_archive(data):
    with _local_operation():
        return _analyze(ingest_zip(data))


@router.post("/analyze/zip", response_model=Analysis, openapi_extra={
    "requestBody": {"required": True, "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}},
})
async def analyze_archive(request: Request) -> Analysis:
    if request.headers.get("content-type", "").split(";")[0] != "application/zip":
        raise HTTPException(415, "Send an application/zip request body.")
    content = await request.body()
    if len(content) > configured_limit("MAX_ARCHIVE_BYTES", MAX_ARCHIVE_BYTES):
        raise HTTPException(413, "ZIP exceeds the local archive byte limit.")
    return await run_in_threadpool(_analyze_archive, content)


@router.post("/plan", response_model=Plan)
def plan(request: PlanRequest) -> Plan:
    with _local_operation():
        _, analysis = load_snapshot(request.repository_id)
        return create_plan(analysis)


@router.post("/migrate", response_model=Report)
def migrate(request: MigrationRequest) -> Report:
    with _local_operation():
        snapshot, analysis = load_snapshot(request.repository_id)
        plan = create_plan(analysis)
        if (request.source_sha256, request.plan_id) != (snapshot.source_sha256, plan.plan_id):
            raise HTTPException(409, "The migration plan does not match this original snapshot.")
        result = migrate_snapshot(snapshot, analysis, plan, request.options)
        publish(analysis.repository_id, render_artifacts(result.report, snapshot.files, result.candidate,
                                                         result.original_observations))
        try:
            record_repository(result.report)
        except (OSError, sqlite3.Error):
            logger.warning("Could not record local repository metrics.")
        return result.report


@router.get("/{repository_id}/report", response_model=Report)
def report(repository_id: str) -> Report:
    with _local_operation():
        return load_report(repository_id)


@router.get("/{repository_id}/artifacts/{artifact_id}")
def download(repository_id: str, artifact_id: str):
    with _local_operation():
        name, data = artifact(repository_id, artifact_id)
        return Response(data, media_type="application/zip" if name.endswith(".zip") else "application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{name}"',
                                 "X-Content-Type-Options": "nosniff"})
