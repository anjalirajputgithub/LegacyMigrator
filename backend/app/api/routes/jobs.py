"""Submit and observe local repository migration jobs."""

import asyncio
from contextlib import contextmanager
import json
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Path, Query, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, StreamingResponse

from app.agent.llm import ProviderConfigurationError
from app.jobs import queue, store
from app.repository.ingestion import RepositoryInputError
from app.repository.models import MigrationRequest, Report
from app.repository.workspace import ARTIFACT_NAMES, WorkspaceMissing

router = APIRouter(prefix="/jobs")
Identifier = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


JobState = Literal["queued", "running", "cancel_requested", "cancelled", "completed", "failed"]


class Job(BaseModel):
    job_id: str
    repository_id: str
    status: JobState
    stage: str
    created_at: float
    updated_at: float
    finished_at: float | None
    error: str | None
    provider: str  # Historical jobs retain the provider recorded at submission.
    migration_status: str | None
    verification_status: str | None


@contextmanager
def _errors():
    try:
        yield
    except (store.Missing, WorkspaceMissing) as error:
        raise HTTPException(404, str(error)) from None
    except store.Conflict as error:
        raise HTTPException(409, str(error)) from None
    except store.Capacity as error:
        raise HTTPException(429, str(error)) from None
    except (RepositoryInputError, ProviderConfigurationError) as error:
        raise HTTPException(422, str(error)) from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "Local job storage is unavailable.") from None


@router.post("", status_code=202, response_model=Job)
def submit(request: MigrationRequest,
           idempotency_key: Annotated[str | None, Header(max_length=128, min_length=1)] = None):
    with _errors():
        job = store.submit(request, idempotency_key)
        if job["status"] == "queued":
            queue.dispatch(job["job_id"])
        return store.get(job["job_id"])


@router.get("", response_model=list[Job])
def jobs(limit: Annotated[int, Query(ge=1, le=100)] = 25, offset: Annotated[int, Query(ge=0)] = 0,
         status: JobState | None = None):
    with _errors():
        return store.list_jobs(limit, offset, status)


@router.get("/{job_id}", response_model=Job)
def status(job_id: Identifier):
    with _errors():
        return store.get(job_id)


@router.post("/{job_id}/cancel", response_model=Job)
def cancel(job_id: Identifier):
    with _errors():
        return store.cancel(job_id)


def _report(job_id):
    if store.get(job_id)["status"] != "completed":
        raise store.Missing("A completed migration report is not available.")
    return Report.model_validate_json((store.directory(job_id) / "result" / "report.json").read_bytes())


@router.get("/{job_id}/report", response_model=Report)
def report(job_id: Identifier):
    with _errors():
        return _report(job_id)


@router.get("/{job_id}/artifacts/{artifact_id}")
def artifact(job_id: Identifier, artifact_id: Identifier):
    with _errors():
        report = _report(job_id)
        name = next((ARTIFACT_NAMES[kind] for kind, identifier in report.artifacts.items()
                     if identifier == artifact_id), None)
        if not name:
            raise store.Missing("Artifact not found for this job.")
        return FileResponse(store.directory(job_id) / "result" / name, filename=name,
                            headers={"X-Content-Type-Options": "nosniff"})


@router.get("/{job_id}/events")
async def events(job_id: Identifier, request: Request,
                 last_event_id: Annotated[int | None, Header(ge=0, le=2**63 - 1)] = None,
                 after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0):
    with _errors():
        await run_in_threadpool(store.get, job_id)

    async def stream():
        cursor = last_event_id if last_event_id is not None else after
        idle = 0
        first_read = True
        while not await request.is_disconnected():
            try:
                job, first, rows = await run_in_threadpool(store.events, job_id, cursor)
            except (store.Missing, OSError, sqlite3.Error):
                return
            if first_read and cursor and first and cursor < first:
                yield f"event: reset\ndata: {json.dumps(job, separators=(',', ':'))}\n\n"
            first_read = False
            for seq, payload in rows:
                cursor = seq
                yield f"id: {seq}\nevent: progress\ndata: {payload}\n\n"
            if job["status"] in store.TERMINAL:
                return
            if rows or idle >= 30:
                if not rows:
                    yield ": heartbeat\n\n"
                idle = 0
            await asyncio.sleep(0.5)
            idle += 1

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
