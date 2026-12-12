"""
REAL Docker tests -- the proof the sandbox is actually locked down.

These are skipped automatically when Docker isn't running or the image
isn't pulled. Run them yourself:

    docker pull python:3.12-slim
    python -m pytest tests/test_sandbox_integration.py -v

Trick used below: each "probe" is itself a unit test that PASSES only if
the lockdown holds. E.g. the network probe asserts that a web request
raises an error; if the container had internet, the request would succeed,
the assertion would fail, and the verdict would be "failed".
"""

import subprocess

import pytest

from app.sandbox.docker_runner import DockerSandbox, IMAGES, docker_resource_error


def _docker_ready() -> bool:
    try:
        if docker_resource_error():
            return False
        subprocess.run(["docker", "image", "inspect", IMAGES["python"]], capture_output=True, timeout=15, check=True)
        return True
    except Exception:
        return False


pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not _docker_ready(), reason="Docker, resource controls, or the Python sandbox image are unavailable"),
]

CODE = "def add(a, b):\n    return a + b\n"


def run(code, tests, timeout=25):
    return DockerSandbox(timeout_s=timeout).run_tests("python", code, tests)


def probe(body):
    """Wrap a test body into a unittest file."""
    return f"import unittest\nclass T(unittest.TestCase):\n    def test_probe(self):\n" + "".join(f"        {l}\n" for l in body.splitlines())


def test_correct_code_is_verified():
    r = run(CODE, "import unittest\nfrom solution import add\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n")
    assert (r.status, r.tests_run, r.tests_failed) == ("passed", 1, 0)


def test_wrong_code_fails():
    r = run("def add(a, b):\n    return a - b\n", "import unittest\nfrom solution import add\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n")
    assert r.status == "failed" and r.tests_failed == 1


def test_infinite_loop_times_out_and_leaves_no_container_behind():
    r = run("def spin():\n    while True:\n        pass\n", "import unittest\nfrom solution import spin\nclass T(unittest.TestCase):\n    def test_spin(self):\n        spin()\n", timeout=6)
    assert r.status == "timeout"
    left = subprocess.run(["docker", "ps", "-q", "--filter", "name=legacy-sandbox-"], capture_output=True, text=True).stdout.strip()
    assert left == ""


def test_network_is_blocked():
    r = run("x = 1\n", probe("import urllib.request\nwith self.assertRaises(OSError):\n    urllib.request.urlopen('http://example.com', timeout=3)"))
    assert r.status == "passed", r.output


def test_cannot_write_outside_the_scratch_dir():
    r = run("x = 1\n", probe("with self.assertRaises(OSError):\n    open('/pwned.txt', 'w')"))
    assert r.status == "passed", r.output


def test_scratch_dir_is_writable():
    r = run("x = 1\n", probe("open('/tmp/ok.txt', 'w').write('hi')"))
    assert r.status == "passed", r.output


def test_runs_as_non_root():
    r = run("x = 1\n", probe("import os\nself.assertNotEqual(os.getuid(), 0)"))
    assert r.status == "passed", r.output


def test_memory_bomb_is_killed_not_verified():
    r = run("x = 1\n", probe("blob = b'x' * (1024 * 1024 * 1024)"))
    assert r.status == "failed", r.output