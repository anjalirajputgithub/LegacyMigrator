"""Exercise the production migration service with Docker and live Groq calls."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.api.routes.migrate import execute_migration
from app.characterization.executor import candidate_runtime, runtime_info
from app.characterization.models import Options
from app.differential.models import Settings
from app.models.schemas import MigrateRequest
from app.sandbox.docker_runner import docker_resource_error

SCENARIOS = {
    "python-division": (
        "python",
        "def divide(n, divisor=2.5):\n    return (n / 2, -n / 2, n / divisor)\n",
        "def divide(n, divisor=2.5):\n    return (n / 2, -n / 2, n / divisor)\n",
    ),
    "python-iterator": (
        "python",
        "def sequence(size=3):\n    try:\n        return range(int(size))\n    except (ValueError, TypeError):\n        return []\n",
        "def sequence(size=3):\n    try:\n        return iter(range(int(size)))\n    except (ValueError, TypeError):\n        return []\n",
    ),
    "javascript-coercion": (
        "javascript",
        "function coerces(value) { var one = 1; return value == one; }",
        "function coerces(value) { return value === 1; }",
    ),
    "javascript-scope": (
        "javascript",
        "function scope(flag) { var first = value; if (flag) { var value = 2; } return [first, value]; }",
        "function scope(flag) { const first = value; if (flag) { let value = 2; } return [first, value]; }",
    ),
    "javascript-nullish": (
        "javascript",
        "function maybe(value) { if (value) return value; }",
        "function maybe(value) { return value || null; }",
    ),
}


def preflight(language: str) -> list[str]:
    blockers = []
    if not os.environ.get("GROQ_API_KEY", "").strip():
        blockers.append("GROQ_API_KEY is absent from the environment and local .env.")
    if language == "javascript" and shutil.which("node") is None:
        blockers.append("Node.js 20+ is required on PATH for target syntax checking.")
    original = runtime_info(language)
    if not original.enabled:
        blockers.append("Set CHARACTERIZATION_ENABLE_PYTHON2=1 to enable the Python 2.7 original runtime.")
    docker_error = docker_resource_error()
    if docker_error:
        blockers.append(docker_error)
    if docker_error is None:
        for image in dict.fromkeys((original.image, candidate_runtime(language).image)):
            try:
                subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=5, check=True)
            except (OSError, subprocess.SubprocessError):
                blockers.append(f"The configured runtime image {image} is unavailable locally.")
    return blockers


def outcome(response, mode: str) -> str:
    if response.verified:
        selected = next((attempt for attempt in response.repair_history
                         if attempt.attempt == response.selected_attempt), None)
        if selected and selected.repair_trigger == "differential":
            return "automatic_differential_repair_verified"
        if mode == "autonomous" and response.attempt_count == 1:
            return "autonomous_first_attempt_verified"
        return "verified_after_other_repair"
    return response.migration_status


def _attempt_payload(event):
    return {
        "history": event.history.model_dump(mode="json"),
        "candidate": event.code,
        "static_validation": asdict(event.validation) if event.validation else None,
        "differential": event.differential.model_dump(mode="json") if event.differential else None,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--mode", choices=("autonomous", "controlled-initial"), default="autonomous")
    parser.add_argument("--cases", type=int, choices=range(1, 13), default=3, metavar="1–12")
    args = parser.parse_args(argv)
    language, source, seed = SCENARIOS[args.scenario]
    controlled = args.mode == "controlled-initial"
    payload = {"execution": "live_groq", "mode": args.mode, "scenario": args.scenario, "original_source": source}
    blockers = preflight(language)
    if blockers:
        print(json.dumps({**payload, "outcome": "blocked_before_execution", "blockers": blockers}, indent=2))
        return 2

    attempts = []
    request = MigrateRequest(
        language=language, code=source,
        characterization=Options(max_total_cases=args.cases, max_cases_per_function=args.cases),
        differential_verification=Settings(
            max_attempts=3, max_llm_calls=6, max_cases=args.cases, max_sandbox_s=180,
        ),
    )
    # Use temporary datasets and metrics so intentionally bad seeds do not
    # alter the operator's existing migration history.
    local_keys = ("METRICS_DB", "CHARACTERIZATION_DATA_DIR")
    previous = {key: os.environ.get(key) for key in local_keys}
    try:
        with TemporaryDirectory(prefix="legacymigrator-live-demo-") as temp:
            os.environ["METRICS_DB"] = str(Path(temp) / "metrics.sqlite")
            os.environ["CHARACTERIZATION_DATA_DIR"] = str(Path(temp) / "datasets")
            response = execute_migration(request, initial_candidate=seed if controlled else None,
                                         on_attempt=attempts.append)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    evidence = response.evidence.model_dump(mode="json") if response.evidence else None
    final = response.differential.model_dump(mode="json") if response.differential else None
    print(json.dumps({
        **payload, "outcome": outcome(response, args.mode),
        "characterization": response.characterization.model_dump(mode="json") if response.characterization else None,
        "initial_candidate": attempts[0].code if attempts else None,
        "attempts": [_attempt_payload(event) for event in attempts],
        "selected_candidate": response.final_code,
        "selected_attempt": response.selected_attempt,
        "final_differential": final,
        "evidence": evidence,
        "repair_count": response.repair_count,
        "llm_request_count": response.llm_request_count,
        "duration_s": response.migration_duration_s,
        "migration_status": response.migration_status,
        "verified": response.verified,
        "failure_reason": response.failure_reason,
    }, indent=2))
    return 0 if response.verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
