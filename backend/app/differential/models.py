"""Fixed policies and observable evidence for a differential session."""

from typing import Literal

from pydantic import Field, JsonValue

from app.characterization.models import Model, Observation

Status = Literal["equivalent_on_tested_inputs", "regression_detected", "partial", "unsupported", "error", "skipped"]
CaseStatus = Literal["matched", "mismatched", "unsupported", "nondeterministic", "timeout", "error", "skipped"]
Provenance = Literal["captured", "local_dataset", "external_dataset"]


class Policy(Model):
    strict_types: bool = True
    compare_stdout: bool = True
    compare_exception_messages: bool = True
    abs_tolerance: float = Field(0, ge=0, le=1_000_000, allow_inf_nan=False)
    rel_tolerance: float = Field(0, ge=0, le=1, allow_inf_nan=False)


class Settings(Model):
    characterization_id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    comparison_policy: Policy = Field(default_factory=Policy)
    max_cases: int = Field(12, ge=1, le=64)
    max_sandbox_s: float = Field(90, ge=2, le=300, allow_inf_nan=False)
    max_attempts: int | None = Field(None, ge=1, le=10)
    max_llm_calls: int = Field(20, ge=1, le=21)
    max_counterexamples: int = Field(4, ge=1, le=12)
    max_feedback_bytes: int = Field(8192, ge=256, le=16_384)
    holdout_seed: int = Field(42, ge=0, le=2**32 - 1)
    auto_repair: bool = True


class Difference(Model):
    category: str
    path: str
    detail: str


class CaseResult(Model):
    case_id: str
    function: str
    arguments: tuple[JsonValue, ...]
    partition: Literal["visible", "holdout", "excluded"]
    status: CaseStatus
    difference: Difference | None = None
    expected: Observation | None = None
    actual: Observation | None = None
    original_exit_code: int | None = None
    candidate_exit_code: int | None = None
    infrastructure_error: bool = False
    executed: bool = False
    duration_s: float = 0
    detail: str | None = None


class Counterexample(Model):
    case_id: str
    function: str
    arguments: tuple[JsonValue, ...]
    expected: Observation
    actual: Observation | None
    original_exit_code: int | None
    candidate_exit_code: int | None
    partition: Literal["visible", "holdout", "excluded"]
    difference: Difference


class Holdout(Model):
    available: bool
    planned: int
    matched: int
    mismatched: int
    status: Literal["unavailable", "passed", "failed", "incomplete"]


class Attempt(Model):
    attempt: int
    proposal_origin: Literal["llm", "controlled_seed"] = "llm"
    reviewer_verdict: Literal["approve", "revise"] | None
    syntax_valid: bool | None
    unit_test_status: str | None
    differential_status: Status | None
    holdout_status: str | None
    matched_cases: int = 0
    mismatched_cases: int = 0
    infrastructure_errors: int = 0
    unsupported_cases: int = 0
    skipped_cases: int = 0
    executed_cases: int = 0
    differential_duration_s: float = 0
    repair_trigger: str | None = None
    failure_reason: str | None


class Report(Model):
    status: Status
    provenance: Provenance
    dataset_id: str | None
    source_sha256: str
    migrated_sha256: str
    policy: Policy
    total_cases: int
    eligible_cases: int
    executed_cases: int
    matched_cases: int
    mismatched_cases: int
    unsupported_cases: int
    nondeterministic_cases: int
    timeout_cases: int
    error_cases: int
    infrastructure_errors: int
    skipped_cases: int
    match_rate: float | None
    verified_case_fraction: float | None
    coverage: Literal["unavailable"] = "unavailable"
    holdout: Holdout
    duration_s: float
    cases: tuple[CaseResult, ...]
    limitations: tuple[str, ...]
    counterexamples: tuple[Counterexample, ...] = ()
