"""Submit a real Phase 9 repository job, then poll and save its evidence."""

import argparse
import json
from pathlib import Path
from time import monotonic, sleep

from run_repository_demo import ARTIFACTS, call, fixture_archive, show_report

TERMINAL = {"completed", "failed", "cancelled"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=("python", "javascript"))
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cancel-running", action="store_true", help="Request cancellation after the worker starts.")
    args = parser.parse_args()
    base = args.api.rstrip("/")
    analysis = call(base, "/repositories/analyze/zip", fixture_archive(args.language), archive=True)
    key = {"repository_id": analysis["repository_id"]}
    plan = call(base, "/repositories/plan", key)
    job = call(base, "/jobs", {**key, "plan_id": plan["plan_id"], "source_sha256": plan["source_sha256"],
                              "options": {"max_execution_s": 240, "max_differential_cases": 9}})
    args.output.mkdir(parents=True, exist_ok=True)
    args.output.joinpath("analysis.json").write_text(json.dumps(analysis, indent=2), encoding="utf-8")
    args.output.joinpath("plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    route = "/jobs/" + job["job_id"]
    print(f"Job {job['job_id']} · provider {job['provider']} · {base + route + '/events'}", flush=True)
    deadline = monotonic() + 600
    last_progress = None
    requested = False
    while True:
        progress = (job["status"], job["stage"])
        if progress != last_progress:
            print(" · ".join(progress), flush=True)
            last_progress = progress
        if args.cancel_running and job["status"] == "running" and not requested:
            job = call(base, route + "/cancel", {})
            requested = True
            continue
        if job["status"] in TERMINAL:
            break
        if monotonic() >= deadline:
            raise SystemExit(f"Client polling timed out. Check {base + route} for the current job state.")
        sleep(0.5)
        job = call(base, route)

    args.output.joinpath("job.json").write_text(json.dumps(job, indent=2), encoding="utf-8")
    if job["status"] == "completed":
        report = call(base, route + "/report")
        for kind, identifier in report["artifacts"].items():
            payload = call(base, f"{route}/artifacts/{identifier}", download=True)
            (args.output / ARTIFACTS[kind]).write_bytes(payload)
        show_report(report)
        if args.cancel_running:
            raise SystemExit("Execution finished before cancellation was acknowledged.")
        if report["status"] not in {"completed", "no_changes"}:
            raise SystemExit(1)
    elif not (args.cancel_running and requested and job["status"] == "cancelled"):
        raise SystemExit(job.get("error") or f"Job ended in state {job['status']}.")
    print(f"Evidence and status saved in {args.output}.")


if __name__ == "__main__":
    main()
