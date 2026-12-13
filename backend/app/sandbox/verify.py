"""Translate an isolated sandbox run into an API verdict."""

from app.diagnostics import safe_diagnostic
from app.sandbox.docker_runner import get_sandbox

OUTPUT_TAIL = 4000


def skipped_verification(message: str) -> dict:
    return {"status": "skipped", "tests_run": None, "tests_failed": None,
            "duration_s": None, "output": message}


def verify_migration(language: str, code: str, tests: str | None, sandbox=None, *, timeout_s: float | None = None) -> dict:
    if not tests or not tests.strip():
        return skipped_verification("No tests supplied. The migration is unverified.")

    try:
        options = {} if timeout_s is None else {"timeout_s": timeout_s}
        run = (sandbox or get_sandbox()).run_tests(language, code, tests, **options)
    except Exception:
        return {**skipped_verification("Sandbox execution could not start or complete."), "status": "error"}

    status = run.status
    output = run.output
    if status == "passed":
        if run.tests_run and run.tests_run > 0 and run.tests_failed == 0:
            status = "verified"
        else:
            status, output = "error", "The sandbox did not report a successful run with executed tests."
    return {
        "status": status, "tests_run": run.tests_run, "tests_failed": run.tests_failed,
        "duration_s": round(run.duration_s, 2), "output": safe_diagnostic(output, OUTPUT_TAIL),
    }
