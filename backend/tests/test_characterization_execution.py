import base64
import json
from unittest.mock import Mock

from app.characterization.executor import Capture, DockerExecutor, MARKER, runtime_info
from app.characterization.models import Input, Observation, RuntimeInfo
from app.sandbox.docker_runner import RunResult

INPUT = Input(function="legacy", arguments=(1,), strategy="baseline")


def wire(data):
    return MARKER + json.dumps(data) + "\n"


def test_validates_observation_protocol_and_preserves_types():
    sandbox = Mock()
    sandbox.run_original.return_value = RunResult("passed", wire({
        "status": "observed", "observation": {
            "kind": "returned", "result": {"type": "bool", "value": True}, "stdout": "hello\n",
        },
    }), exit_code=0)
    executor = DockerExecutor(sandbox)
    result = executor.run(RuntimeInfo(id="node", image="node:20-slim", enabled=True), "original source", INPUT, 3)
    assert result.status == "observed"
    assert result.observation.result.type == "bool"
    assert sandbox.run_original.call_args.args[1] == "original source"


def test_rejects_inconsistent_or_ambiguous_harness_output():
    sandbox = Mock()
    executor = DockerExecutor(sandbox)
    runtime = RuntimeInfo(id="node", image="node:20-slim", enabled=True)
    invalid = wire({"status": "observed", "observation": {"kind": "raised", "stdout": ""}})
    for output in (invalid, invalid * 2, "unstructured stdout"):
        sandbox.run_original.return_value = RunResult("passed", output, 0)
        assert executor.run(runtime, "source", INPUT, 3).status == "error"


def test_python2_is_disabled_unless_opted_in(monkeypatch):
    monkeypatch.delenv("CHARACTERIZATION_ENABLE_PYTHON2", raising=False)
    sandbox = Mock()
    executor = DockerExecutor(sandbox)
    result = executor.run(runtime_info("python"), "source", INPUT, 3)
    assert result.status == "unsupported"
    sandbox.run_original.assert_not_called()
    monkeypatch.setenv("CHARACTERIZATION_ENABLE_PYTHON2", "1")
    assert runtime_info("python").enabled


def test_missing_runtime_error_stays_an_error():
    sandbox = Mock()
    sandbox.run_original.return_value = RunResult("error", "Sandbox image is missing.", 125)
    capture = DockerExecutor(sandbox).run(runtime_info("javascript"), "source", INPUT, 3)
    assert capture.status == "infrastructure_error"
    assert capture.exit_code == 125
    assert capture.observation is None


def test_python_codec_preserves_null_bool_int_float_bytes_and_collections():
    from app.characterization.harnesses.python27 import tagged

    assert tagged(None)["type"] == "null"
    assert tagged(False) != tagged(0)
    assert tagged(3) != tagged(3.0)
    assert tagged((1,))["type"] == "tuple"
    assert tagged([1])["type"] == "list"
    assert tagged(b"\xff") == {"type": "bytes", "value": base64.b64encode(b"\xff").decode()}


def test_original_runner_reuses_phase5_docker_flags_and_fixed_commands(monkeypatch):
    import subprocess
    from app.sandbox import docker_runner as dr

    capture = Mock(return_value=subprocess.CompletedProcess([], 0, b"", b""))
    monkeypatch.setattr(dr, "_capture", capture)
    monkeypatch.setattr(dr, "docker_resource_error", lambda timeout=5: None)
    monkeypatch.delenv("CHARACTERIZATION_ENABLE_PYTHON2", raising=False)
    sandbox = dr.DockerSandbox(timeout_s=5)
    assert sandbox.run_original("python2.7", "source", "harness", "{}", 2).status == "error"
    capture.assert_not_called()

    monkeypatch.setenv("CHARACTERIZATION_ENABLE_PYTHON2", "1")
    assert sandbox.run_original("python2.7", "source", "harness", "{}", 2).status == "passed"
    command, _ = capture.call_args.args
    assert "python:2.7.18-slim" in command
    assert command[-1].endswith("exec python -B harness.py")
    for flag in ("--network", "--read-only", "--user", "--memory", "--pids-limit", "--cpus",
                 "--cap-drop", "--tmpfs", "--security-opt", "--log-driver", "--pull"):
        assert flag in command
    assert "--volume" not in command and "--mount" not in command
    assert capture.call_args.kwargs["timeout"] <= 2


def test_accepts_exception_category_message_and_stdout_from_harness():
    sandbox = Mock()
    sandbox.run_original.return_value = RunResult("passed", wire({
        "status": "observed", "observation": {
            "kind": "raised", "exception": {"category": "RangeError", "message": "outside range"},
            "stdout": "legacy output\n",
        },
    }), exit_code=0)
    result = DockerExecutor(sandbox).run(runtime_info("javascript"), "source", INPUT, 3)
    assert result.observation.exception.category == "RangeError"
    assert result.observation.exception.message == "outside range"
    assert result.observation.stdout == "legacy output\n"
    assert result.observation.result is None
