"""
Turns a sandbox run into the verdict the API reports.

    verified  tests ran in the sandbox and all passed
    failed    tests ran and at least one failed (or the process was killed)
    timeout   tests didn't finish in time (usually an infinite loop)
    error     the sandbox itself failed (Docker down, no tests found, ...)
              -> says nothing about the migration
    skipped   no tests were supplied, so nothing was checked
"""

from app.sandbox.docker_runner import get_sandbox

OUTPUT_TAIL = 4000


def verify_migration(language: str, code: str, tests: str | None, sandbox=None) -> dict:
    if not tests or not tests.strip():
        return {"status": "skipped", "tests_run": None, "tests_failed": None,
                "duration_s": None, "output": "No tests supplied, so this migration was not verified."}

    try:
        run = (sandbox or get_sandbox()).run_tests(language, code, tests)
    except Exception as e:  # a sandbox bug must never lose the migration result
        return {"status": "error", "tests_run": None, "tests_failed": None,
                "duration_s": None, "output": f"Sandbox crashed: {e}"}

    return {
        "status": "verified" if run.status == "passed" else run.status,
        "tests_run": run.tests_run,
        "tests_failed": run.tests_failed,
        "duration_s": round(run.duration_s, 2),
        "output": run.output[-OUTPUT_TAIL:],
    }