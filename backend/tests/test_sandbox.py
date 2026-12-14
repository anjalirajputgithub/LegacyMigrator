"""
Unit tests for the sandbox. None of these need Docker: they check the
docker command we build, the result classification, and (on Linux/mac) the
exact shell script the container runs. The real "is it actually locked
down?" proof is test_sandbox_integration.py, which needs Docker.
"""

import os
import shutil
import subprocess
import sys
import tarfile
import io
from unittest.mock import patch, MagicMock

import pytest

from app.sandbox import docker_runner as dr
from app.sandbox.docker_runner import (
    DockerSandbox, build_docker_command, build_script, make_tar, parse_counts, OUTPUT_LIMIT,
)
from app.sandbox.verify import verify_migration

PY_OK = "test_a (test_solution.T) ... ok\n\n----------------------------------------------------------------------\nRan 2 tests in 0.001s\n\nOK\n"
PY_FAIL = "FAIL: test_a\n\nRan 3 tests in 0.002s\n\nFAILED (failures=1, errors=1)\n"
TAP_OK = "TAP version 13\n# tests 3\n# pass 3\n# fail 0\n"
TAP_FAIL = "TAP version 13\n# tests 4\n# pass 3\n# fail 1\n"


def _proc(code, out="", err=""):
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=out.encode(), stderr=err.encode())


def _flag(cmd, flag):
    return cmd[cmd.index(flag) + 1]


# ---------- the lockdown contract ----------

def test_command_has_every_lockdown_flag():
    cmd = build_docker_command("python", "c1")
    assert _flag(cmd, "--network") == "none"
    assert _flag(cmd, "--memory") == dr.MEMORY
    assert _flag(cmd, "--memory-swap") == dr.MEMORY      # equal => no swap
    assert _flag(cmd, "--cpus") == dr.CPUS
    assert _flag(cmd, "--pids-limit") == dr.PIDS_LIMIT
    assert "--read-only" in cmd
    assert _flag(cmd, "--cap-drop") == "ALL"
    assert _flag(cmd, "--security-opt") == "no-new-privileges"
    assert _flag(cmd, "--user") != "0" and not _flag(cmd, "--user").startswith("0:")
    assert _flag(cmd, "--pull") == "never"
    assert "--rm" in cmd
    assert _flag(cmd, "--log-driver") == "none"


def test_scratch_dir_is_the_only_writable_mount():
    cmd = build_docker_command("python", "c1")
    assert _flag(cmd, "--tmpfs").startswith("/tmp:rw")
    assert "size=" in _flag(cmd, "--tmpfs")


def test_no_host_mounts_and_not_privileged():
    for lang in ("python", "javascript"):
        cmd = build_docker_command(lang, "c1")
        assert "-v" not in cmd and "--volume" not in cmd and "--mount" not in cmd
        assert "--privileged" not in cmd


def test_each_language_uses_its_own_image_and_runner():
    py = build_docker_command("python", "c1")
    js = build_docker_command("javascript", "c1")
    assert dr.IMAGES["python"] in py and "unittest" in py[-1]
    assert dr.IMAGES["javascript"] in js and "--test" in js[-1]


# ---------- tar + parsing ----------

def test_make_tar_round_trips():
    data = make_tar({"solution.py": "x = 1", "test_solution.py": "y = 2"})
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        assert tar.extractfile("solution.py").read() == b"x = 1"
        assert sorted(tar.getnames()) == ["solution.py", "test_solution.py"]


def test_parse_python_counts():
    assert parse_counts("python", PY_OK) == (2, 0)
    assert parse_counts("python", PY_FAIL) == (3, 2)
    assert parse_counts("python", "garbage") == (None, None)


def test_parse_tap_counts():
    assert parse_counts("javascript", TAP_OK) == (3, 0)
    assert parse_counts("javascript", TAP_FAIL) == (4, 1)


# ---------- run_tests with docker mocked out ----------

def _run(language="python", **kw):
    with patch.object(dr, "docker_resource_error", return_value=None), \
         patch.object(dr, "_capture", **kw), patch.object(dr.subprocess, "run") as cleanup:
        return DockerSandbox(timeout_s=1).run_tests(language, "code", "tests"), cleanup


def test_passing_tests():
    r, _ = _run(return_value=_proc(0, PY_OK))
    assert (r.status, r.tests_run, r.tests_failed) == ("passed", 2, 0)


def test_failing_tests():
    r, _ = _run(return_value=_proc(1, PY_FAIL))
    assert (r.status, r.tests_run, r.tests_failed) == ("failed", 3, 2)


def test_exit_zero_with_zero_tests_is_not_verified():
    r, _ = _run(return_value=_proc(0, "Ran 0 tests in 0.000s\n\nOK\n"))
    assert r.status == "error" and "No tests" in r.output


def test_exit_zero_with_unreadable_output_is_not_verified():
    r, _ = _run(return_value=_proc(0, "something unexpected"))
    assert r.status == "error"


def test_timeout_kills_the_container_itself():
    r, m = _run(side_effect=subprocess.TimeoutExpired("docker", 1))
    assert r.status == "timeout"
    cleanup = m.call_args.args[0]
    assert cleanup[:3] == ["docker", "rm", "-f"] and cleanup[3].startswith("legacy-sandbox-")


def test_docker_not_installed():
    with patch.object(dr.subprocess, "run", side_effect=FileNotFoundError()):
        result = DockerSandbox().run_tests("python", "code", "tests")
    assert result.status == "error" and "not installed" in result.output


def test_docker_daemon_down_is_an_error_not_a_failure():
    r, _ = _run(return_value=_proc(1, "", "error during connect: open //./pipe/docker_engine"))
    assert r.status == "error" and "Start Docker Desktop" in r.output


def test_missing_image_tells_you_how_to_fix_it():
    r, _ = _run(return_value=_proc(125, "", "docker: Error response from daemon: No such image: python:3.12-slim."))
    assert r.status == "error" and "docker pull python:3.12-slim" in r.output


def test_oom_kill_is_a_failure_with_a_hint():
    r, _ = _run(return_value=_proc(137, ""))
    assert r.status == "failed" and "memory" in r.output


def test_unsupported_language():
    r = DockerSandbox().run_tests("ruby", "c", "t")
    assert r.status == "error"


# ---------- verify_migration ----------

class FakeSandbox:
    def __init__(self, result=None, boom=False):
        self.result, self.boom, self.calls = result, boom, 0

    def run_tests(self, language, code, tests):
        self.calls += 1
        if self.boom:
            raise RuntimeError("kaput")
        return self.result


def test_no_tests_means_skipped_and_sandbox_untouched():
    sb = FakeSandbox()
    for tests in (None, "", "   \n"):
        assert verify_migration("python", "x", tests, sb)["status"] == "skipped"
    assert sb.calls == 0


def test_passed_is_reported_as_verified():
    sb = FakeSandbox(dr.RunResult("passed", "ok", 0, 2, 0, 1.234))
    v = verify_migration("python", "x", "tests", sb)
    assert v["status"] == "verified" and v["tests_run"] == 2 and v["duration_s"] == 1.23


def test_other_statuses_pass_through():
    for status in ("failed", "timeout", "error"):
        sb = FakeSandbox(dr.RunResult(status, "out"))
        assert verify_migration("python", "x", "tests", sb)["status"] == status


def test_sandbox_crash_does_not_lose_the_migration():
    v = verify_migration("python", "x", "tests", FakeSandbox(boom=True))
    assert v["status"] == "error" and "kaput" not in v["output"]


# ---------- the real shell script, run locally (no Docker) ----------

posix_only = pytest.mark.skipif(os.name != "posix" or not shutil.which("tar"), reason="needs a posix shell and tar")


def _run_script_locally(language, files, interpreter_swap):
    shutil.rmtree("/tmp/work", ignore_errors=True)
    script = build_script(language)
    for old, new in interpreter_swap.items():
        script = script.replace(old, new)
    return subprocess.run(["sh", "-c", script], input=make_tar(files), capture_output=True, timeout=60)


@posix_only
def test_script_python_pass_and_fail_exit_codes():
    ok = _run_script_locally("python", {
        "solution.py": "def add(a, b):\n    return a + b\n",
        "test_solution.py": "import unittest\nfrom solution import add\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
    }, {"python -m": f"{sys.executable} -m"})
    assert ok.returncode == 0 and parse_counts("python", ok.stdout.decode()) == (1, 0)

    bad = _run_script_locally("python", {
        "solution.py": "def add(a, b):\n    return a - b\n",
        "test_solution.py": "import unittest\nfrom solution import add\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
    }, {"python -m": f"{sys.executable} -m"})
    assert bad.returncode != 0 and parse_counts("python", bad.stdout.decode()) == (1, 1)


@posix_only
def test_script_truncates_runaway_output_but_keeps_the_summary():
    r = _run_script_locally("python", {
        "solution.py": "x = 1\n",
        "test_solution.py": "import unittest\nclass T(unittest.TestCase):\n    def test_spam(self):\n        print('x' * 500000)\n",
    }, {"python -m": f"{sys.executable} -m"})
    assert len(r.stdout) <= OUTPUT_LIMIT
    assert parse_counts("python", r.stdout.decode()) == (1, 0)


@posix_only
@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_script_javascript_pass_and_fail():
    test_js = "const test = require('node:test');\nconst assert = require('node:assert');\nconst { add } = require('./solution');\ntest('adds', () => assert.strictEqual(add(1, 2), 3));\n"
    ok = _run_script_locally("javascript", {"solution.js": "exports.add = (a, b) => a + b;\n", "solution.test.js": test_js}, {})
    assert ok.returncode == 0 and parse_counts("javascript", ok.stdout.decode()) == (1, 0)

    bad = _run_script_locally("javascript", {"solution.js": "exports.add = (a, b) => a - b;\n", "solution.test.js": test_js}, {})
    assert bad.returncode != 0 and parse_counts("javascript", bad.stdout.decode()) == (1, 1)

def test_all_skipped_python_tests_are_not_verified():
    output = "Ran 2 tests in 0.001s\n\nOK (skipped=2)\n"
    run = dr.classify("python", 0, output, dr.IMAGES["python"], 0.1)
    assert run.status == "error" and run.tests_run == 0


def test_all_skipped_node_tests_are_not_verified():
    output = "# tests 2\n# pass 0\n# fail 0\n# cancelled 0\n# skipped 1\n# todo 1\n"
    run = dr.classify("javascript", 0, output, dr.IMAGES["javascript"], 0.1)
    assert run.status == "error" and run.tests_run == 0


def test_redacts_secrets_from_sandbox_output(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "sample-local-credential")
    sb = FakeSandbox(dr.RunResult("failed", "failure sample-local-credential", 1, 1, 1))
    verification = verify_migration("python", "x", "tests", sb)
    assert "sample-local-credential" not in verification["output"]
    assert "[redacted]" in verification["output"]


def test_sandbox_refuses_docker_without_resource_controls():
    with patch.object(dr.subprocess, "run", return_value=_proc(0, "false false false false")):
        result = DockerSandbox().run_tests("python", "x = 1", "tests")
    assert result.status == "error" and "resource controls" in result.output


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_host_capture_keeps_only_a_bounded_tail(newline):
    payload = b"x" * 100000 + newline + b"final" + newline
    command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
    output = dr._capture(command, payload, timeout=5)
    assert output.returncode == 0
    assert len(output.stdout) == OUTPUT_LIMIT
    assert output.stdout.endswith(b"final" + newline)
