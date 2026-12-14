"""Translate the isolated harness protocol into typed capture results."""

import base64
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Literal

from app.characterization.input_generator import input_key
from app.characterization.models import Input, Observation, RuntimeInfo
from app.diagnostics import safe_diagnostic
from app.sandbox.docker_runner import IMAGES, get_sandbox, python2_enabled, python2_image

MARKER = "LM_CHARACTERIZATION_V1 "


@dataclass(frozen=True)
class Capture:
    status: Literal["observed", "unsupported", "timeout", "error", "infrastructure_error", "missing_entrypoint", "exited"]
    observation: Observation | None = None
    exit_code: int | None = None
    duration_s: float = 0
    detail: str | None = None


def runtime_info(language: str) -> RuntimeInfo:
    if language == "python":
        return RuntimeInfo(id="python2.7", image=python2_image(), enabled=python2_enabled())
    return RuntimeInfo(id="node", image=IMAGES["javascript"], enabled=True)


@lru_cache(maxsize=2)
def _harness(runtime: str) -> str:
    filename = "node.cjs" if runtime == "node" else "python27.py"
    return (Path(__file__).with_name("harnesses") / filename).read_text(encoding="utf-8")


def _tag(value, depth=0, *, allow_type_only=False):
    if depth > 8 or type(value) is not dict or value.keys() != {"type", "value"}:
        raise ValueError("Invalid tagged value")
    kind, payload = value["type"], value["value"]
    if kind in ("null", "undefined", "missing") and payload is None:
        return
    if allow_type_only and kind in ("range", "iterator") and payload is None:
        return
    if kind == "bool" and type(payload) is bool:
        return
    if kind == "int" and isinstance(payload, str) and re.fullmatch(r"-?\d{1,1234}", payload):
        return
    if kind == "string" and isinstance(payload, str):
        return
    if kind in ("float", "number") and isinstance(payload, str) and re.fullmatch(
        r"-?(?:\d{1,24}(?:\.\d{1,24})?(?:[eE][+-]?\d{1,3})?|inf(?:inity)?|nan)", payload, re.IGNORECASE,
    ):
        return
    if kind == "bytes" and isinstance(payload, str):
        base64.b64decode(payload, validate=True)
        return
    if type(payload) is list and len(payload) <= 64:
        if kind in ("list", "tuple", "set", "frozenset", "array"):
            for item in payload:
                _tag(item, depth + 1, allow_type_only=allow_type_only)
            return
        if kind in ("object", "dict"):
            keys = set()
            for pair in payload:
                if type(pair) is not list or len(pair) != 2:
                    raise ValueError("Invalid mapping entry")
                if kind == "dict":
                    _tag(pair[0], depth + 1, allow_type_only=allow_type_only)
                elif type(pair[0]) is not str:
                    raise ValueError("Invalid object name")
                key = json.dumps(pair[0], sort_keys=True)
                if key in keys:
                    raise ValueError("Duplicate mapping key")
                keys.add(key)
                _tag(pair[1], depth + 1, allow_type_only=allow_type_only)
            return
    raise ValueError("Invalid typed value")


def _parse(output: str, *, allow_type_only=False) -> tuple[str, Observation | None, str | None]:
    lines = [line for line in output.split("\n") if line.startswith(MARKER)]
    if len(lines) != 1 or len(lines[0]) > 15_000:
        raise ValueError("Invalid runner response frame")
    payload = json.loads(lines[0][len(MARKER):])
    json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if type(payload) is not dict:
        raise ValueError("Invalid runner response")
    status = payload.get("status")
    if status == "exited" and set(payload) == {"status", "exit_code"} and type(payload["exit_code"]) is int:
        if not 0 <= payload["exit_code"] <= 255:
            raise ValueError("Exit status is out of range")
        return status, None, str(payload["exit_code"])
    if (status in ("error", "unsupported", "infrastructure_error", "missing_entrypoint")
            and set(payload) == {"status", "detail"} and isinstance(payload["detail"], str)):
        return status, None, safe_diagnostic(payload["detail"], 240)
    if status != "observed" or set(payload) != {"status", "observation"}:
        raise ValueError("Invalid runner result status")
    return status, validate_observation(payload["observation"], allow_type_only=allow_type_only), None


def validate_observation(raw, *, allow_type_only=False) -> Observation:
    encoded = json.dumps(raw, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) > 18_000:
        raise ValueError("Observation is too large")
    observation = Observation.model_validate(raw, strict=True)
    if observation.kind == "returned":
        if observation.result is None or observation.exception is not None:
            raise ValueError("Missing return value")
        _tag(raw["result"], allow_type_only=allow_type_only)
    elif observation.exception is None or observation.result is not None:
        raise ValueError("Missing exception")
    if observation.stdout_encoding == "base64":
        base64.b64decode(observation.stdout, validate=True)
    return observation


class DockerExecutor:
    def __init__(self, sandbox=None):
        self.sandbox = sandbox

    def run(self, runtime: RuntimeInfo, source: str, case: Input, timeout_s: float) -> Capture:
        if not runtime.enabled:
            return Capture("unsupported", detail="Python 2 characterization requires explicit local opt-in.")
        request = json.dumps({"function": case.function, "arguments": json.loads(input_key(case.arguments))},
                             ensure_ascii=False, separators=(",", ":"))
        try:
            raw = (self.sandbox or get_sandbox()).run_original(runtime.id, source, _harness(runtime.id),
                                                               request, timeout_s)
        except (OSError, ValueError):
            return Capture("infrastructure_error", detail="The approved sandbox runtime could not start.")
        return capture_result(raw, runtime)


def capture_result(raw, runtime: RuntimeInfo) -> Capture:
    common = {"exit_code": raw.exit_code, "duration_s": raw.duration_s}
    if raw.status == "timeout":
        return Capture("timeout", detail="Original execution timed out.", **common)
    if raw.status == "error":
        return Capture("infrastructure_error", detail=safe_diagnostic(raw.output, 300), **common)
    if raw.status != "passed" or raw.exit_code != 0:
        return Capture("error", detail="Original execution exited without a complete observation.", **common)
    try:
        status, observation, detail = _parse(raw.output, allow_type_only=runtime.id == "python3")
    except (ValueError, RecursionError):
        return Capture("error", detail="Original execution produced an invalid observation.", **common)
    if status == "exited":
        return Capture(status, exit_code=int(detail), duration_s=raw.duration_s)
    return Capture(status, observation, detail=detail, **common)

def candidate_runtime(language: str) -> RuntimeInfo:
    if language == "python":
        return RuntimeInfo(id="python3", image=IMAGES["python"], enabled=True)
    return runtime_info(language)
