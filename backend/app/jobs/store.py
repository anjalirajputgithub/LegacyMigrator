"""Durable job metadata. Repository contents and result bytes live on disk."""

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from time import time

from app.agent.llm import provider_settings
from app.metrics import _connect, insert_repository
from app.repository.models import Report
from app.repository.planner import create_plan
from app.repository.workspace import DEFAULT_DIR, load_snapshot, new_id, write_tree

TERMINAL = {"completed", "failed", "cancelled"}
ID = re.compile(r"[0-9a-f]{32}")
LEASE_SECONDS = 30
DISPATCH_INTERVAL = 5
DISPATCH_RETRIES = 4

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS repository_jobs (
      id TEXT PRIMARY KEY, idem TEXT UNIQUE, fingerprint TEXT NOT NULL, request TEXT NOT NULL, provider TEXT NOT NULL,
      status TEXT NOT NULL, stage TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
      finished REAL, lease REAL, container TEXT, dispatch_at REAL NOT NULL DEFAULT 0,
      dispatch_errors INTEGER NOT NULL DEFAULT 0, startup_errors INTEGER NOT NULL DEFAULT 0,
      bytes INTEGER NOT NULL, error TEXT,
      migration_status TEXT, verification_status TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS repository_job_events (
      seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, event TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS repository_events_job ON repository_job_events (job_id, seq)",
)


class Conflict(ValueError):
    pass


class Capacity(ValueError):
    pass


class Missing(LookupError):
    pass


def setting(name, default, maximum):
    return min(maximum, max(1, int(os.getenv("JOB_" + name, default))))


def root():
    directory = Path(os.getenv("JOB_DATA_DIR") or DEFAULT_DIR.parent / "jobs").resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def directory(job_id):
    if not ID.fullmatch(job_id):
        raise Missing("Migration job not found.")
    return root() / job_id


@contextmanager
def transaction(*, write=False):
    connection = _connect()
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            for ddl in _SCHEMA:
                connection.execute(ddl)
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
    finally:
        connection.close()


def _row(conn, job_id):
    row = conn.execute("SELECT * FROM repository_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise Missing("Migration job not found.")
    return row


def _public(row):
    return {
        "job_id": row["id"], "repository_id": json.loads(row["request"])["repository_id"],
        "status": row["status"], "stage": row["stage"], "created_at": row["created"],
        "updated_at": row["updated"], "finished_at": row["finished"], "error": row["error"],
        "provider": json.loads(row["provider"])["name"],
        "migration_status": row["migration_status"], "verification_status": row["verification_status"],
    }


def _event(conn, job_id, stage, detail=None):
    state = _row(conn, job_id)["status"]
    conn.execute("UPDATE repository_jobs SET stage=?, updated=? WHERE id=?", (stage, time(), job_id))
    conn.execute("INSERT INTO repository_job_events(job_id,event) VALUES (?,?)", (
        job_id, json.dumps({"stage": stage, "state": state, "at": time(), **(detail or {})}, separators=(",", ":")),
    ))
    conn.execute("""DELETE FROM repository_job_events WHERE job_id=? AND seq <
                 (SELECT MIN(seq) FROM
                   (SELECT seq FROM repository_job_events WHERE job_id=? ORDER BY seq DESC LIMIT ?))""",
                 (job_id, job_id, setting("EVENT_LIMIT", 250, 2000)))


def get(job_id):
    with transaction() as conn:
        return _public(_row(conn, job_id))


def list_jobs(limit, offset, status=None):
    with transaction() as conn:
        return [_public(row) for row in conn.execute(
            "SELECT * FROM repository_jobs WHERE (? IS NULL OR status=?) "
            "ORDER BY created DESC,id DESC LIMIT ? OFFSET ?", (status, status, limit, offset))]


def prune():
    with transaction(write=True) as conn:
        now = time()
        expired = conn.execute("SELECT id FROM repository_jobs WHERE status='queued' AND created<?",
                               (now - setting("QUEUE_TTL_SECONDS", 3600, 86400),)).fetchall()
        for row in expired:
            _finish(conn, row["id"], "failed", "The job expired before a worker could start it.")
        rows = conn.execute("""SELECT id FROM repository_jobs WHERE finished<? AND container IS NULL""",
                            (time() - setting("RETENTION_SECONDS", 86400, 2592000),)).fetchall()
        for row in rows:
            path = directory(row["id"])
            if path.exists():
                shutil.rmtree(path)
            conn.execute("DELETE FROM repository_job_events WHERE job_id=?", (row["id"],))
            conn.execute("DELETE FROM repository_jobs WHERE id=?", (row["id"],))
        for path in root().iterdir():
            if (ID.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
                    and now - path.stat().st_mtime > 60
                    and conn.execute("SELECT 1 FROM repository_jobs WHERE id=?", (path.name,)).fetchone() is None):
                shutil.rmtree(path)


def submit(request, idempotency):
    prune()
    body = request.model_dump_json()
    fingerprint = hashlib.sha256(body.encode()).hexdigest()
    idem = hashlib.sha256(idempotency.encode()).hexdigest() if idempotency else None
    created_path = None
    try:
        with transaction(write=True) as conn:
            row = conn.execute("SELECT * FROM repository_jobs WHERE idem=?", (idem,)).fetchone() if idem else None
            if row is not None:
                if row["fingerprint"] != fingerprint:
                    raise Conflict("The idempotency key already belongs to a different request.")
                return _public(row)
            queued = conn.execute("SELECT COUNT(*) FROM repository_jobs WHERE status='queued'").fetchone()[0]
            if queued >= setting("MAX_QUEUED", 8, 100):
                raise Capacity("The repository job queue is full.")
            if request.options.max_execution_s > setting("MAX_DURATION_SECONDS", 300, 300):
                raise Conflict("The requested execution budget exceeds the local job duration limit.")
            provider = json.dumps(asdict(provider_settings()), sort_keys=True)
            snapshot, analysis = load_snapshot(request.repository_id)
            plan = create_plan(analysis)
            if (request.source_sha256, request.plan_id) != (snapshot.source_sha256, plan.plan_id):
                raise Conflict("The migration plan does not match this original snapshot.")
            encoded_analysis = analysis.model_dump_json().encode("utf-8")
            snapshot_bytes = sum(map(len, snapshot.files.values())) + len(encoded_analysis)
            reserved = snapshot_bytes + setting("MAX_ARTIFACT_BYTES", 16_000_000, 64_000_000)
            used = conn.execute("SELECT COALESCE(SUM(bytes),0) FROM repository_jobs").fetchone()[0]
            if used + reserved > setting("STORAGE_BYTES", 160_000_000, 2_000_000_000):
                raise Capacity("The local job storage budget is full.")
            job_id = new_id()
            created_path = directory(job_id)
            created_path.mkdir()
            write_tree(created_path / "original", snapshot.files)
            (created_path / "analysis.json").write_bytes(encoded_analysis)
            now = time()
            conn.execute("""INSERT INTO repository_jobs
                (id,idem,fingerprint,request,provider,status,stage,created,updated,bytes)
                VALUES (?,?,?,?,?,'queued','queued',?,?,?)""",
                         (job_id, idem, fingerprint, body, provider, now, now, reserved))
            _event(conn, job_id, "queued")
            return _public(_row(conn, job_id))
    except BaseException:
        if created_path is not None:
            shutil.rmtree(created_path, ignore_errors=True)
        raise


def cancel(job_id):
    with transaction(write=True) as conn:
        current = _row(conn, job_id)["status"]
        if current == "queued":
            _finish(conn, job_id, "cancelled")
        elif current == "running":
            conn.execute("UPDATE repository_jobs SET status='cancel_requested' WHERE id=?", (job_id,))
            _event(conn, job_id, "cancel_requested")
        return _public(_row(conn, job_id))


def events(job_id, after):
    with transaction() as conn:
        row = _row(conn, job_id)
        first = conn.execute("SELECT MIN(seq) FROM repository_job_events WHERE job_id=?", (job_id,)).fetchone()[0]
        rows = conn.execute("SELECT seq,event FROM repository_job_events WHERE job_id=? AND seq>? ORDER BY seq",
                            (job_id, after)).fetchall()
        return _public(row), first, [(item["seq"], item["event"]) for item in rows]


def due():
    with transaction() as conn:
        return [row[0] for row in conn.execute(
            "SELECT id FROM repository_jobs WHERE status='queued' AND dispatch_at<=? ORDER BY created LIMIT 100",
            (time(),))]


def reserve_dispatch(job_id):
    with transaction(write=True) as conn:
        return conn.execute("""UPDATE repository_jobs SET dispatch_at=? WHERE id=? AND status='queued'
                            AND dispatch_at<=?""", (time() + DISPATCH_INTERVAL, job_id, time())).rowcount == 1


def dispatch_result(job_id, error=False):
    with transaction(write=True) as conn:
        row = _row(conn, job_id)
        if row["status"] != "queued":
            return
        attempts = row["dispatch_errors"] + 1 if error else 0
        conn.execute("UPDATE repository_jobs SET dispatch_errors=? WHERE id=?", (attempts, job_id))
        if attempts >= DISPATCH_RETRIES:
            _finish(conn, job_id, "failed", "Redis delivery failed after bounded retries.")
        elif error:
            _event(conn, job_id, "redis_retry", {"attempt": attempts})


def claim(job_id):
    with transaction(write=True) as conn:
        row = _row(conn, job_id)
        if row["status"] != "queued":
            return None
        active = conn.execute("SELECT COUNT(*) FROM repository_jobs WHERE status IN ('running','cancel_requested')").fetchone()[0]
        if active >= setting("MAX_CONCURRENT", 1, 4):
            return None
        conn.execute("UPDATE repository_jobs SET status='running',lease=? WHERE id=?", (time() + LEASE_SECONDS, job_id))
        _event(conn, job_id, "running")
        return row["request"], row["provider"]


def retry_snapshot(job_id):
    """Retry a local read error before any model or sandbox calls have run."""
    with transaction(write=True) as conn:
        row = _row(conn, job_id)
        if row["status"] == "cancel_requested":
            _finish(conn, job_id, "cancelled")
        elif row["status"] == "running":
            attempts = row["startup_errors"] + 1
            if attempts > 2:
                _finish(conn, job_id, "failed", "The job snapshot could not be read after bounded retries.")
            else:
                conn.execute("""UPDATE repository_jobs SET status='queued',lease=NULL,dispatch_at=?,startup_errors=?
                             WHERE id=?""", (time() + DISPATCH_INTERVAL, attempts, job_id))
                _event(conn, job_id, "snapshot_retry", {"attempt": attempts})


def heartbeat(job_id):
    with transaction(write=True) as conn:
        row = _row(conn, job_id)
        if row["status"] in ("running", "cancel_requested"):
            conn.execute("UPDATE repository_jobs SET lease=? WHERE id=?", (time() + LEASE_SECONDS, job_id))
        return row["status"]


def progress(job_id, stage, detail):
    with transaction(write=True) as conn:
        if _row(conn, job_id)["status"] == "running":
            _event(conn, job_id, stage, detail)


def container(job_id, name):
    with transaction(write=True) as conn:
        row = _row(conn, job_id)
        if name is not None and row["container"] is not None and name != row["container"]:
            raise RuntimeError("A previous sandbox still requires cleanup.")
        conn.execute("UPDATE repository_jobs SET container=? WHERE id=?", (name, job_id))


def interrupted():
    with transaction() as conn:
        return [(row["id"], row["container"]) for row in conn.execute("""SELECT id,container FROM repository_jobs
            WHERE (status IN ('running','cancel_requested') AND lease<?)
               OR (finished IS NOT NULL AND container IS NOT NULL)""", (time(),))]


def _finish(conn, job_id, status, error=None, report=None):
    path = directory(job_id)
    used = sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
    conn.execute("""UPDATE repository_jobs SET status=?, finished=?, lease=NULL,error=?, bytes=?,
                  migration_status=?,verification_status=? WHERE id=?""",
                 (status, time(), error, used, report.status if report else None,
                  report.verification.status if report else None, job_id))
    _event(conn, job_id, status)


def finish(job_id, error=None, report: Report | None = None, *, interrupted_run=False):
    with transaction(write=True) as conn:
        row = _row(conn, job_id)
        if row["status"] not in ("running", "cancel_requested"):
            return
        if interrupted_run and row["lease"] >= time():
            return
        if row["container"] is not None:
            conn.execute("UPDATE repository_jobs SET lease=0,error=? WHERE id=?",
                         ("Sandbox cleanup is pending. The worker will retry.", job_id))
            if row["stage"] != "cleanup_pending":
                _event(conn, job_id, "cleanup_pending")
            return
        if row["status"] == "cancel_requested":
            shutil.rmtree(directory(job_id) / "result", ignore_errors=True)
            _finish(conn, job_id, "cancelled", error)
        elif report is None:
            shutil.rmtree(directory(job_id) / "result", ignore_errors=True)
            _finish(conn, job_id, "failed", error)
        else:
            insert_repository(conn, report)
            _finish(conn, job_id, "completed", report=report)
