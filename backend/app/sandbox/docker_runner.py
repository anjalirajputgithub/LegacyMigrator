"""
Runs a migrated file's tests inside a locked-down Docker container.

The container gets:
  - no network                      (--network none)
  - capped memory / CPU / processes (--memory, --cpus, --pids-limit)
  - a read-only root filesystem     (--read-only), with one small scratch dir (/tmp)
  - no Linux capabilities, no privilege escalation, a non-root user
  - NO host folders mounted. The code and tests are streamed in through
    stdin as a tar archive and unpacked into the scratch dir, so the
    container can't see anything on your machine.

Only stdlib test runners are used (unittest for Python, node:test for JS),
because with the network off nothing can be pip/npm-installed at runtime.
"""

import io
import os
import re
import subprocess
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

OUTPUT_LIMIT = 20_000  # bytes of test output kept (the END, where the summary is)
MEMORY = "256m"
CPUS = "0.5"
PIDS_LIMIT = "64"
TMPFS = "/tmp:rw,noexec,nosuid,size=16m"

IMAGES = {
    "python": os.environ.get("SANDBOX_PYTHON_IMAGE", "python:3.12-slim"),
    "javascript": os.environ.get("SANDBOX_NODE_IMAGE", "node:20-slim"),
}
CODE_FILE = {"python": "solution.py", "javascript": "solution.js"}
TEST_FILE = {"python": "test_solution.py", "javascript": "solution.test.js"}
TEST_COMMAND = {
    "python": "python -m unittest -v test_solution",
    "javascript": "node --test --test-reporter=tap solution.test.js",
}

_DOCKER_DOWN_MARKERS = (
    "Cannot connect to the Docker daemon",
    "error during connect",
    "Is the docker daemon running",
)


@dataclass
class RunResult:
    status: Literal["passed", "failed", "timeout", "error"]
    output: str
    exit_code: int | None = None
    tests_run: int | None = None
    tests_failed: int | None = None
    duration_s: float = 0.0


class Sandbox(Protocol):
    def run_tests(self, language: str, code: str, tests: str) -> RunResult: ...


# ---------- pure helpers (unit-testable without Docker) ----------

def make_tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def build_script(language: str) -> str:
    """Shell run inside the container: unpack stdin into /tmp/work, run the
    tests, keep their output in a size-capped file, print only its tail, and
    exit with the test runner's own exit code."""
    return (
        "mkdir -p /tmp/work && tar -x -f - -C /tmp/work && cd /tmp/work && "
        f"{TEST_COMMAND[language]} > /tmp/out.txt 2>&1; code=$?; "
        f"tail -c {OUTPUT_LIMIT} /tmp/out.txt; exit $code"
    )


def build_docker_command(language: str, container_name: str, image: str | None = None) -> list[str]:
    return [
        "docker", "run", "--rm", "-i",
        "--name", container_name,
        "--pull", "never",              # fail fast if the image is missing, never download mid-run
        "--network", "none",
        "--memory", MEMORY, "--memory-swap", MEMORY,
        "--cpus", CPUS,
        "--pids-limit", PIDS_LIMIT,
        "--read-only",
        "--tmpfs", TMPFS,
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-e", "HOME=/tmp",
        "-w", "/tmp",
        image or IMAGES[language],
        "sh", "-c", build_script(language),
    ]


def parse_counts(language: str, output: str) -> tuple[int | None, int | None]:
    """(tests_run, tests_failed) read from the runner's own summary."""
    if language == "python":
        m = re.search(r"^Ran (\d+) tests? in", output, re.M)
        if not m:
            return None, None
        failed = 0
        f = re.search(r"^FAILED \((.*)\)", output, re.M)
        if f:
            failed = sum(int(n) for kind, n in re.findall(r"(failures|errors)=(\d+)", f.group(1)))
        return int(m.group(1)), failed

    tests = re.search(r"^# tests (\d+)", output, re.M)
    fail = re.search(r"^# fail (\d+)", output, re.M)
    if not tests:
        return None, None
    return int(tests.group(1)), int(fail.group(1)) if fail else 0


def classify(language: str, returncode: int, output: str, image: str, duration: float) -> RunResult:
    """Turn (exit code + output) into a verdict. Order matters: first rule out
    'the sandbox itself broke' so infrastructure problems are never blamed on
    the migration."""
    def result(status, out=output, **kw):
        return RunResult(status, out, returncode, duration_s=duration, **kw)

    if returncode != 0 and any(m in output for m in _DOCKER_DOWN_MARKERS):
        return result("error", "Docker doesn't seem to be running. Start Docker Desktop and retry.\n\n" + output)
    if returncode != 0 and "No such image" in output:
        return result("error", f"Sandbox image is missing. Run: docker pull {image}\n\n{output}")
    if returncode in (125, 126, 127):
        return result("error", f"Sandbox could not start the container (exit {returncode}).\n\n{output}")

    run, failed = parse_counts(language, output)

    if run == 0:
        return result("error", "No tests were found in the test file, so nothing was verified.\n\n" + output,
                      tests_run=0, tests_failed=0)
    if returncode == 0:
        if run is None:
            return result("error", "Tests exited cleanly but the results could not be read, so nothing was verified.\n\n" + output)
        return result("passed", tests_run=run, tests_failed=failed)

    if returncode == 137:
        output += f"\n[sandbox] Process was killed, most likely for exceeding the {MEMORY} memory limit."
    return result("failed", output, tests_run=run, tests_failed=failed)


# ---------- the real thing ----------

class DockerSandbox:
    def __init__(self, timeout_s: float | None = None, max_concurrent: int | None = None):
        self.timeout_s = timeout_s or float(os.environ.get("SANDBOX_TIMEOUT_S", 20))
        # Each container can use 256MB; this stops 40 parallel requests from
        # starting 40 containers on your PC.
        self._slots = threading.BoundedSemaphore(max_concurrent or int(os.environ.get("SANDBOX_MAX_CONCURRENT", 2)))

    def run_tests(self, language: str, code: str, tests: str) -> RunResult:
        if language not in IMAGES:
            return RunResult("error", f"Sandbox doesn't support language '{language}'.")

        name = f"legacy-sandbox-{uuid.uuid4().hex[:12]}"
        image = IMAGES[language]
        cmd = build_docker_command(language, name, image)
        payload = make_tar({CODE_FILE[language]: code, TEST_FILE[language]: tests})

        with self._slots:
            start = time.monotonic()
            try:
                proc = subprocess.run(cmd, input=payload, capture_output=True, timeout=self.timeout_s)
            except subprocess.TimeoutExpired:
                # Killing the `docker` CLI process does NOT stop the container,
                # so kill the container itself.
                self._kill(name)
                return RunResult("timeout", f"Tests did not finish within {self.timeout_s:g}s and were stopped.",
                                 duration_s=time.monotonic() - start)
            except FileNotFoundError:
                return RunResult("error", "Docker is not installed or not on PATH.")
            except OSError as e:
                return RunResult("error", f"Could not run docker: {e}")

        output = (proc.stdout + proc.stderr).decode(errors="replace")
        return classify(language, proc.returncode, output, image, time.monotonic() - start)

    @staticmethod
    def _kill(name: str):
        try:
            subprocess.run(["docker", "kill", name], capture_output=True, timeout=10)
        except Exception:
            pass


_default: DockerSandbox | None = None


def get_sandbox() -> DockerSandbox:
    global _default
    if _default is None:
        _default = DockerSandbox()
    return _default