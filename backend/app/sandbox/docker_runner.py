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
import math
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from filelock import FileLock, Timeout

from app.execution import checkpoint, current_control

MAX_CODE_CHARS = 50_000
MAX_TEST_CHARS = 100_000
OUTPUT_LIMIT = 20_000  # bytes of test output kept (the END, where the summary is)
MEMORY = "256m"
CPUS = "0.5"
PIDS_LIMIT = "64"
PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")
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
    def run_tests(self, language: str, code: str, tests: str, *, timeout_s: float | None = None) -> RunResult: ...


# ---------- pure helpers (unit-testable without Docker) ----------

def python2_enabled() -> bool:
    return os.environ.get("CHARACTERIZATION_ENABLE_PYTHON2") == "1"


def python2_image() -> str:
    return os.environ.get("SANDBOX_PYTHON2_IMAGE", "python:2.7.18-slim")


def make_tar(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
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
    return _docker_command(container_name, image or IMAGES[language], build_script(language))


def _docker_command(container_name: str, image: str, script: str) -> list[str]:
    proxy_names = (*PROXY_VARIABLES, *(name.lower() for name in PROXY_VARIABLES))
    proxy_overrides = [part for name in proxy_names for part in ("-e", f"{name}=")]
    return [
        "docker", "run", "--rm", "-i",
        "--name", container_name,
        "--pull", "never",              # fail fast if the image is missing, never download mid-run
        "--network", "none",
        "--log-driver", "none",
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
        *proxy_overrides,
        "-w", "/tmp",
        image,
        "sh", "-c", script,
    ]


def parse_counts(language: str, output: str) -> tuple[int | None, int | None]:
    """(tests_run, tests_failed) read from the runner's own summary."""
    if language == "python":
        runs = list(re.finditer(r"^Ran (\d+) tests? in", output, re.M))
        if not runs:
            return None, None
        last = runs[-1]
        count = int(last.group(1))
        summary = re.search(r"^(?:OK|FAILED)(?: \((.*)\))?$", output[last.end():], re.M)
        details = (summary.group(1) or "") if summary else ""
        counts = dict(re.findall(r"(failures|errors|skipped)=(\d+)", details))
        failed = int(counts.get("failures", 0)) + int(counts.get("errors", 0))
        return max(0, count - int(counts.get("skipped", 0))), failed

    runs = list(re.finditer(r"^# tests (\d+)$", output, re.M))
    if not runs:
        return None, None
    last = runs[-1]
    counts = dict(re.findall(r"^# (fail|skipped|todo|cancelled) (\d+)$", output[last.end():], re.M))
    not_executed = sum(int(counts.get(key, 0)) for key in ("skipped", "todo", "cancelled"))
    return max(0, int(last.group(1)) - not_executed), int(counts.get("fail", 0))


def classify(language: str, returncode: int, output: str, image: str, duration: float) -> RunResult:
    """Turn (exit code + output) into a verdict. Order matters: first rule out
    'the sandbox itself broke' so infrastructure problems are never blamed on
    the migration."""
    def result(status, out=output, **kw):
        return RunResult(status, out, returncode, duration_s=duration, **kw)

    if returncode != 0 and any(m in output for m in _DOCKER_DOWN_MARKERS):
        return result("error", "Docker doesn't seem to be running. Start Docker Desktop and retry.")
    if returncode != 0 and "No such image" in output:
        return result("error", f"Sandbox image is missing. Run: docker pull {image}")
    if returncode in (125, 126, 127):
        return result("error", f"Sandbox could not start the container (exit {returncode}).")

    run, failed = parse_counts(language, output)

    if run == 0:
        return result("error", "No tests executed. Check for an empty or entirely skipped test suite.\n\n" + output,
                      tests_run=0, tests_failed=0)
    if returncode == 0:
        if run is None:
            return result("error", "Tests exited cleanly but the results could not be read, so nothing was verified.\n\n" + output)
        if failed:
            return result("error", "The runner reported inconsistent test results.", tests_run=run, tests_failed=failed)
        return result("passed", tests_run=run, tests_failed=failed)

    if returncode == 137:
        return result("failed", output + f"\n[sandbox] Process stopped at the {MEMORY} memory limit.",
                      tests_run=run, tests_failed=failed)
    return result("failed", output, tests_run=run, tests_failed=failed)


def docker_resource_error(timeout=5) -> str | None:
    try:
        result = subprocess.run(
            ["docker", "info", "--format", "{{.MemoryLimit}} {{.SwapLimit}} {{.CPUCfsQuota}} {{.PidsLimit}}"],
            capture_output=True, text=True, timeout=timeout, check=True,
        )
    except FileNotFoundError:
        return "Docker is not installed or not on PATH."
    except (OSError, subprocess.SubprocessError):
        return "Docker is unavailable. Start Docker Desktop or check the local daemon."
    if result.stdout.split() != ["true"] * 4:
        return "Docker resource controls are unavailable. Enable memory, swap, CPU and PID limits."
    return None


def _capture(command: list[str], payload: bytes, timeout: float) -> subprocess.CompletedProcess:
    """Drain both streams and retain a fixed-size tail in host memory."""
    output = bytearray()
    with tempfile.TemporaryFile() as stdin:
        stdin.write(payload)
        stdin.seek(0)
        with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            def drain():
                while block := proc.stdout.read1(8192):
                    output.extend(block)
                    del output[:-OUTPUT_LIMIT]

            reader = threading.Thread(target=drain)
            reader.start()
            try:
                if current_control() is None:
                    proc.wait(timeout=timeout)
                else:
                    deadline = time.monotonic() + timeout
                    while True:
                        checkpoint()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        try:
                            proc.wait(timeout=min(0.2, remaining))
                            break
                        except subprocess.TimeoutExpired:
                            continue
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            finally:
                reader.join()
    return subprocess.CompletedProcess(command, proc.returncode, bytes(output), b"")


class DockerSandbox:
    def __init__(self, timeout_s: float | None = None, max_concurrent: int | None = None):
        self.timeout_s = float(os.environ.get("SANDBOX_TIMEOUT_S", 20)) if timeout_s is None else timeout_s
        if not math.isfinite(self.timeout_s) or not 0 < self.timeout_s <= 300:
            raise ValueError("Sandbox timeout must be between 0 and 300 seconds.")
        slots = int(os.environ.get("SANDBOX_MAX_CONCURRENT", 2)) if max_concurrent is None else max_concurrent
        if not 1 <= slots <= 8:
            raise ValueError("Sandbox concurrency must be between 1 and 8.")
        self.max_concurrent = slots

    def _acquire_slot(self, budget):
        base = Path(os.environ.get("SANDBOX_LOCK_DIR") or Path(__file__).resolve().parents[2] / "data" / "sandbox-locks")
        base.mkdir(parents=True, exist_ok=True)
        slots = [FileLock(str(base / f"{index}.lock")) for index in range(self.max_concurrent)]
        while budget() > 0:
            checkpoint()
            for lock in slots:
                try:
                    lock.acquire(timeout=0)
                    return lock
                except Timeout:
                    continue
            time.sleep(max(0, min(0.05, budget())))
        return None

    def run_tests(self, language: str, code: str, tests: str, *, timeout_s: float | None = None) -> RunResult:
        if language not in IMAGES:
            return RunResult("error", "Unsupported sandbox language.")
        if len(code) > MAX_CODE_CHARS or len(tests) > MAX_TEST_CHARS:
            return RunResult("error", "Code or tests exceed sandbox input limits.")

        image = IMAGES[language]
        raw = self._run(image, build_script(language), {CODE_FILE[language]: code, TEST_FILE[language]: tests},
                        timeout_s=timeout_s)
        if raw.exit_code is None:
            return raw
        return classify(language, raw.exit_code, raw.output, image, raw.duration_s)

    def run_original(self, runtime: str, code: str, harness: str, request: str,
                     timeout_s: float) -> RunResult:
        if runtime == "python2.7":
            if not python2_enabled():
                return RunResult("error", "Legacy Python 2 execution is disabled.")
            image, extension, command = python2_image(), "py", "python -B harness.py"
        elif runtime == "python3":
            image, extension, command = IMAGES["python"], "py", "python -B harness.py 3"
        elif runtime == "node":
            image, extension, command = IMAGES["javascript"], "js", "node harness.cjs"
        else:
            return RunResult("error", "Unsupported characterization runtime.")
        if len(code) > MAX_CODE_CHARS or len(request.encode("utf-8")) > 9000:
            return RunResult("error", "Original source or argument data exceeds sandbox limits.")
        harness_file = "harness.py" if extension == "py" else "harness.cjs"
        files = {f"original.{extension}": code, harness_file: harness, "request.json": request}
        script = "mkdir -p /tmp/work && tar -x -f - -C /tmp/work && cd /tmp/work && exec " + command
        raw = self._run(image, script, files, timeout_s=timeout_s)
        if raw.exit_code in (125, 126, 127) or (
            raw.exit_code and any(marker in raw.output for marker in _DOCKER_DOWN_MARKERS)
        ):
            return RunResult("error", f"Cannot start the approved runtime image {image}. Check Docker and pull the image.",
                             exit_code=raw.exit_code, duration_s=raw.duration_s)
        return raw

    def run_repository(self, runtime: str, files: dict[str, bytes], timeout_s: float, *,
                       harness: str | None = None, request: str | None = None) -> RunResult:
        from app.repository.ingestion import MAX_FILES, MAX_TOTAL_BYTES, configured_limit, safe_path

        if (len(files) > configured_limit("MAX_FILES", MAX_FILES)
                or sum(map(len, files.values())) > configured_limit("MAX_TOTAL_BYTES", MAX_TOTAL_BYTES)):
            return RunResult("error", "Repository payload exceeds isolated execution limits.")
        payload = {f"repo/{safe_path(path)}": data for path, data in files.items()}
        if runtime == "python2.7":
            if not python2_enabled():
                return RunResult("error", "Legacy Python 2 execution is disabled.")
            image, runner, module = python2_image(), "python -B harness.py", "harness.py"
        elif runtime == "python3":
            image, runner, module = IMAGES["python"], "python -B harness.py 3", "harness.py"
        elif runtime == "node":
            image, runner, module = IMAGES["javascript"], "node harness.cjs", "harness.cjs"
        else:
            return RunResult("error", "Unsupported repository runtime.")

        script = "mkdir -p /tmp/work && tar -x -f - -C /tmp/work && cd /tmp/work && "
        if harness is not None:
            if not request or len(request.encode("utf-8")) > 10_000:
                return RunResult("error", "Repository case exceeds the argument limit.")
            payload.update({module: harness, "request.json": request})
            raw = self._run(image, script + "exec " + runner, payload, timeout_s=timeout_s)
            if raw.exit_code in (125, 126, 127) or (
                raw.exit_code and any(marker in raw.output for marker in _DOCKER_DOWN_MARKERS)
            ):
                return RunResult("error", "The approved repository runtime image could not start.",
                                 exit_code=raw.exit_code, duration_s=raw.duration_s)
            return raw

        if runtime == "python2.7":
            return RunResult("error", "Repository unit tests use the target runtime.")
        runner = "python -B -m unittest discover -v" if runtime == "python3" else "node --test --test-reporter=tap"
        raw = self._run(image, script + "cd repo && exec " + runner, payload, timeout_s=timeout_s)
        if raw.exit_code is None:
            return raw
        language = "python" if runtime == "python3" else "javascript"
        return classify(language, raw.exit_code, raw.output, image, raw.duration_s)

    def _run(self, image: str, script: str, files: dict[str, str | bytes], *, timeout_s: float | None = None) -> RunResult:
        started = time.monotonic()
        limit = self.timeout_s if timeout_s is None else min(self.timeout_s, timeout_s)
        name = f"legacy-sandbox-{uuid.uuid4().hex[:12]}"
        cmd = _docker_command(name, image, script)
        payload = make_tar(files)

        def budget():
            return limit - (time.monotonic() - started)

        try:
            slot = self._acquire_slot(budget)
        except OSError:
            return RunResult("error", "Local sandbox slot storage is unavailable.")
        if slot is None:
            return RunResult("error", "Sandbox capacity is busy. Try again when another operation finishes.")
        try:
            remaining = budget() if timeout_s is not None else 5
            if remaining <= 0:
                return RunResult("timeout", "The sandbox deadline expired before execution.")
            error = docker_resource_error(timeout=min(5, remaining))
            if error:
                return RunResult("error", error, duration_s=time.monotonic() - started)
            remaining = budget() if timeout_s is not None else limit
            if remaining <= 0:
                return RunResult("timeout", "The sandbox deadline expired before execution.")
            control = current_control()
            if control is not None:
                control.check()
                control.set_container(name)
            finished = False
            try:
                proc = _capture(cmd, payload, timeout=remaining)
                finished = proc.returncode == 0
            except subprocess.TimeoutExpired:
                if control is None:
                    self._remove(name)
                return RunResult("timeout", f"Sandbox execution exceeded the {limit:g}s limit.",
                                 duration_s=time.monotonic() - started)
            except OSError:
                if control is None:
                    self._remove(name)
                return RunResult("error", "The Docker client could not launch the sandbox.",
                                 duration_s=time.monotonic() - started)
            finally:
                if control is not None and (finished or self._remove(name)):
                    control.set_container(None)
            if proc.returncode and control is None:
                self._remove(name)
            output = (proc.stdout + proc.stderr).decode(errors="replace")
            return RunResult("passed" if proc.returncode == 0 else "failed", output,
                             proc.returncode, duration_s=time.monotonic() - started)
        finally:
            slot.release()

    @staticmethod
    def _remove(name: str) -> bool:
        try:
            result = subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 or b"no such container" in result.stderr.lower()


_default: DockerSandbox | None = None
_default_lock = threading.Lock()


def get_sandbox() -> DockerSandbox:
    global _default
    with _default_lock:
        if _default is None:
            _default = DockerSandbox()
        return _default
