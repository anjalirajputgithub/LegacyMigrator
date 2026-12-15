"""Windows-compatible RQ worker for bounded local repository jobs."""

import argparse
from dataclasses import asdict
import json
import logging
import re
import shutil
import sqlite3
from threading import Event, Thread
from time import monotonic

from filelock import FileLock, Timeout
from rq import SimpleWorker
from rq.serializers import JSONSerializer
from rq.timeouts import TimerDeathPenalty

from app.agent.llm import ProviderConfigurationError, provider_settings
from app.execution import ExecutionStopped, checkpoint, controlled
from app.jobs import queue, store
from app.repository.artifacts import render_artifacts
from app.repository.models import MigrationRequest
from app.repository.orchestrator import migrate_snapshot
from app.repository.planner import create_plan
from app.repository.workspace import ARTIFACT_NAMES, load_snapshot_at
from app.sandbox.docker_runner import DockerSandbox

logger = logging.getLogger(__name__)


class Control:
    def __init__(self, job_id, seconds):
        self.job_id = job_id
        self.cancelled = Event()
        self.deadline = monotonic() + seconds
        self.next_check = 0.0

    def check(self):
        now = monotonic()
        if now >= self.next_check:
            self.next_check = now + 0.2
            if store.get(self.job_id)["status"] == "cancel_requested":
                self.cancelled.set()
        if self.cancelled.is_set():
            raise ExecutionStopped("Cancellation acknowledged by the worker.")
        if now >= self.deadline:
            raise ExecutionStopped("The repository job deadline expired.")

    def event(self, stage, detail):
        store.progress(self.job_id, stage, detail)

    def set_container(self, name):
        store.container(self.job_id, name)


def _heartbeat(job_id, stop):
    while not stop.wait(5):
        try:
            store.heartbeat(job_id)
        except (sqlite3.Error, store.Missing):
            logger.warning("Could not renew the repository job lease.")


def _write_result(path, artifacts):
    limit = store.setting("MAX_ARTIFACT_BYTES", 16_000_000, 64_000_000)
    if sum(map(len, artifacts.values())) > limit:
        raise store.Capacity("The job exceeded its artifact size budget.")
    staging = path / ".result"
    staging.mkdir()
    try:
        for kind, data in artifacts.items():
            checkpoint()
            (staging / ARTIFACT_NAMES[kind]).write_bytes(data)
        checkpoint()
        staging.rename(path / "result")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def execute(job_id):
    try:
        path = store.directory(job_id)
        if not path.is_dir():
            return
        with FileLock(str(path / "execution.lock"), timeout=0):
            raw = store.claim(job_id)
            if raw is None:
                return
            body, submitted_provider = raw
            try:
                request = MigrationRequest.model_validate_json(body)
                if asdict(provider_settings()) != json.loads(submitted_provider):
                    raise ProviderConfigurationError("Worker provider configuration differs from the submitted job.")
            except ProviderConfigurationError as error:
                store.finish(job_id, error=str(error))
                return
            control = Control(job_id, request.options.max_execution_s)
            stop = Event()
            keeper = Thread(target=_heartbeat, args=(job_id, stop), daemon=True)
            keeper.start()
            try:
                with controlled(control):
                    checkpoint("analysis", action="load_validated_snapshot")
                    try:
                        snapshot, analysis = load_snapshot_at(path)
                    except OSError:
                        store.retry_snapshot(job_id)
                        return
                    checkpoint("planning")
                    plan = create_plan(analysis)
                    if (snapshot.source_sha256, plan.plan_id) != (request.source_sha256, request.plan_id):
                        raise ValueError("Stored job snapshot no longer matches its plan.")
                    result = migrate_snapshot(snapshot, analysis, plan, request.options)
                    checkpoint("artifacts")
                    report = result.report.model_copy(update={"run_id": job_id})
                    _write_result(path, render_artifacts(report, snapshot.files, result.candidate,
                                                        result.original_observations))
                store.finish(job_id, report=report)
            except ExecutionStopped as error:
                store.finish(job_id, error=str(error))
            except store.Capacity as error:
                store.finish(job_id, error=str(error))
            except Exception:
                logger.warning("Repository job stopped unexpectedly.")
                store.finish(job_id, error="Repository job execution failed. Check local worker configuration.")
            finally:
                stop.set()
                keeper.join()
    except (Timeout, store.Missing):
        # A concurrent delivery or a deleted terminal job has no work to do.
        return


def recover():
    for job_id, name in store.interrupted():
        path = store.directory(job_id)
        try:
            with FileLock(str(path / "execution.lock"), timeout=0):
                if name and re.fullmatch(r"legacy-sandbox-[0-9a-f]{12}", name) and DockerSandbox._remove(name):
                    store.container(job_id, None)
                shutil.rmtree(path / ".result", ignore_errors=True)
                store.finish(job_id, error="The worker stopped before the repository job finished.",
                             interrupted_run=True)
        except (Timeout, FileNotFoundError, store.Missing):
            continue


def reconcile(redis_queue):
    recover()
    store.prune()
    for job_id in store.due():
        queue.dispatch(job_id, redis_queue)


class LocalWorker(SimpleWorker):
    death_penalty_class = TimerDeathPenalty


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--burst", action="store_true", help="Finish currently queued jobs and exit.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    redis_queue = queue.get_queue()
    # Local cleanup still works when Redis is down.
    recover()
    store.prune()
    redis_queue.connection.ping()
    reconcile(redis_queue)
    stop = Event()

    def supervise():
        while not stop.wait(2):
            try:
                reconcile(redis_queue)
            except Exception:
                logger.warning("Repository job maintenance could not finish. It will be retried.")

    thread = Thread(target=supervise, daemon=True)
    thread.start()
    try:
        worker = LocalWorker([redis_queue], connection=redis_queue.connection, serializer=JSONSerializer)
        worker.work(burst=args.burst)
    finally:
        stop.set()
        thread.join()
        recover()


if __name__ == "__main__":
    main()
