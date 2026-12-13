"""The versioned JSON contract for input generation and observations."""

from hashlib import sha256
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

Language = Literal["python", "javascript"]
Runtime = Literal["python2.7", "python3", "node"]
Status = Literal["completed", "partial", "unsupported", "error"]
CaseStatus = Literal["captured", "nondeterministic", "unsupported", "timeout", "error", "not_run"]


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Options(Model):
    max_functions: int = Field(8, ge=1, le=24)
    max_cases_per_function: int = Field(8, ge=1, le=32)
    max_total_cases: int = Field(12, ge=1, le=64)
    max_input_bytes: int = Field(2048, ge=16, le=8192)
    max_duration_s: float = Field(60, ge=1, le=120, allow_inf_nan=False)
    repeats: int = Field(2, ge=2, le=4)
    seed: int = Field(42, ge=0, le=2**32 - 1)
    llm_assisted: bool = False


class LiteralValue(Model):
    value: JsonValue


class Parameter(Model):
    name: str
    default: LiteralValue | None = None
    hints: tuple[str, ...] = ()


class Boundary(Model):
    parameter: str
    operator: str
    threshold: int | float


class Function(Model):
    name: str
    parameters: tuple[Parameter, ...]
    parameter_count: int
    start_line: int
    end_line: int
    conditions: tuple[str, ...] = ()
    boundaries: tuple[Boundary, ...] = ()
    literals: tuple[JsonValue, ...] = ()
    dependencies: tuple[str, ...] = ()
    external_state: tuple[str, ...] = ()
    nondeterminism_risks: tuple[str, ...] = ()
    supported: bool
    unsupported_reasons: tuple[str, ...] = ()


class Input(Model):
    function: str
    arguments: tuple[JsonValue, ...]
    strategy: Literal["baseline", "boundary", "variation", "omitted", "llm"]


class InputSuggestions(Model):
    arguments: list[list[JsonValue]] = Field(max_length=12)


class TaggedValue(Model):
    type: Literal["null", "undefined", "missing", "bool", "int", "float", "number", "string", "bytes",
                  "list", "tuple", "set", "frozenset", "array", "dict", "object", "range", "iterator"]
    value: JsonValue


class Raised(Model):
    category: str = Field(max_length=100)
    message: str = Field(max_length=1024)


class Observation(Model):
    kind: Literal["returned", "raised"]
    result: TaggedValue | None = None
    exception: Raised | None = None
    stdout: str = Field(max_length=4096)
    stdout_encoding: Literal["utf-8", "base64"] = "utf-8"


class Case(Model):
    id: str
    function: str
    arguments: tuple[JsonValue, ...]
    strategy: Literal["baseline", "boundary", "variation", "omitted", "llm"]
    seed: int
    source_sha256: str
    runtime: Runtime
    status: CaseStatus
    expected: Observation | None = None
    exit_code: int | None = None
    executions: int = 0
    duration_s: float = 0
    detail: str | None = None


class RuntimeInfo(Model):
    id: Runtime
    image: str
    enabled: bool


class Dataset(Model):
    schema_version: Literal[1] = 1
    dataset_id: str | None = None
    status: Status
    language: Language
    runtime: RuntimeInfo
    source_sha256: str
    options: Options
    functions: tuple[Function, ...]
    unsupported_functions: tuple[str, ...]
    discovery_truncated: bool
    supported_functions: int
    generated_cases: int
    captured_cases: int
    nondeterministic_cases: int
    execution_errors: int
    llm_input_requests: int
    duration_s: float
    coverage: Literal["unavailable"] = "unavailable"
    issues: tuple[str, ...]
    cases: tuple[Case, ...]

    def validate_source(self, source: str) -> None:
        if not valid_source_hash(source, self.source_sha256):
            raise ValueError("Characterization dataset is stale for this source.")


def source_hash(source: str) -> str:
    return sha256(source.encode("utf-8")).hexdigest()


def valid_source_hash(source: str, expected: str) -> bool:
    return bool(re.fullmatch("[0-9a-f]{64}", expected)) and source_hash(source) == expected


def case_identifier(source_sha256: str, runtime: str, seed: int, function: str, inputs_key: str) -> str:
    key = json.dumps([source_sha256, runtime, seed, function, inputs_key], ensure_ascii=False, separators=(",", ":"))
    return sha256(key.encode()).hexdigest()
