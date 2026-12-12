"""Real legacy-runtime tests. No fallback executes source outside Docker."""

from pathlib import Path
import subprocess

import pytest

from app.characterization.executor import DockerExecutor, runtime_info
from app.characterization.models import Input, Options
from app.characterization.service import characterize
from app.sandbox.docker_runner import docker_resource_error

pytestmark = pytest.mark.docker
FIXTURES = Path(__file__).with_name("samples")


@pytest.fixture(params=[("python", "characterization_python2.py"), ("javascript", "characterization_es5.js")])
def original(request, monkeypatch, tmp_path):
    language, filename = request.param
    monkeypatch.setenv("CHARACTERIZATION_DATA_DIR", str(tmp_path / "captures"))
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.db"))
    runtime = runtime_info(language)
    reason = docker_resource_error()
    if reason:
        pytest.skip(reason)
    if not runtime.enabled:
        pytest.skip("Python 2 execution requires CHARACTERIZATION_ENABLE_PYTHON2=1.")
    try:
        subprocess.run(["docker", "image", "inspect", runtime.image], capture_output=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        pytest.skip(f"Approved runtime image {runtime.image} is not available locally.")
    return language, runtime, (FIXTURES / filename).read_text(encoding="utf-8")


def test_actual_behavior_from_original_runtime(original):
    language, runtime, source = original
    executor = DockerExecutor()
    if language == "python":
        cases = [
            ("divide", (3, 2), "int", "1"),
            ("divide", (-3, 2), "int", "-2"),
            ("divide", (3.0, 2), "float", "1.5"),
            ("last_name", ("é",), "string", "café:é"),
            ("lookup", ({"x": 7},), "int", "7"),
            ("passes", (50,), "bool", True),
            ("first_or_none", ([],), "null", None),
            ("guarded", (3, 0), "bytes", "emVybw=="),
        ]
        exception, output = ("divide", (3, 0), "ZeroDivisionError"), ("emit", ("hello",), "hello\n")
    else:
        cases = [
            ("same", ("1", 1), "bool", True),
            ("stringify", (3,), "string", "3"),
            ("signed", (-1,), "number", "-2"),
            ("signed", (0,), "number", "1"),
            ("addFromClosure", (2, 3), "number", "5"),
        ]
        exception, output = ("fail", (), "RangeError"), ("fail", (), "legacy output\n")
    for name, args, kind, expected in cases:
        actual = executor.run(runtime, source, Input(function=name, arguments=args, strategy="baseline"), 15)
        assert actual.status == "observed", actual
        assert (actual.observation.result.type, actual.observation.result.value) == (kind, expected)
    f, args, kind = exception
    actual = executor.run(runtime, source, Input(function=f, arguments=args, strategy="baseline"), 15)
    assert actual.observation.exception.category == kind
    f, args, stdout = output
    actual = executor.run(runtime, source, Input(function=f, arguments=args, strategy="baseline"), 15)
    assert actual.observation.stdout == stdout
    if language == "javascript":
        actual = executor.run(runtime, source, Input(function="shapes", arguments=(), strategy="omitted"), 15)
        assert [item["type"] for item in actual.observation.result.value] == [
            "undefined", "missing", "undefined", "null", "array", "object",
        ]


def test_end_to_end_without_user_tests_and_nondeterministic_detection(original):
    language, _, source = original
    data = characterize(source, language, Options(max_cases_per_function=1, max_total_cases=10))
    changing = next(case for case in data.cases if case.function == "changing")
    assert changing.status == "nondeterministic"
    assert changing.expected is None
    assert data.captured_cases > 0 and data.status == "partial"
    if language == "javascript":
        assert "renderText" in data.unsupported_functions
