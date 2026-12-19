"""
Pydantic models define the API's request/response "shape". This is what
gives you automatic validation (e.g. reject requests missing 'code') and
automatic docs at /docs -- you get both for free just by declaring types
here.
"""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from app.characterization.models import Dataset, Options
from app.differential.models import Attempt, Report, Settings


def _utf8_text(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Text must contain valid Unicode.") from None
    return value


Utf8Text = Annotated[str, AfterValidator(_utf8_text)]


class AnalyzeRequest(BaseModel):
    code: Utf8Text = Field(..., description="The source code to analyze", min_length=1, max_length=50_000)
    language: Literal["python", "javascript"] = Field(
        ..., description="Which language grammar/rules to use"
    )


class CharacterizeRequest(AnalyzeRequest, Options):
    source_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class Finding(BaseModel):
    line: int
    rule_id: str
    severity: Literal["info", "warning", "error"]
    message: str
    snippet: str


class AnalyzeResponse(BaseModel):
    language: str
    finding_count: int
    findings: list[Finding]


class DifferentialRequest(Settings):
    language: Literal["python", "javascript"]
    original_code: Utf8Text | None = Field(None, min_length=1, max_length=50_000)
    source_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    migrated_code: Utf8Text = Field(min_length=1, max_length=50_000)
    dataset: Dataset | None = None
    characterization: Options | None = None


class MigrateRequest(BaseModel):
    differential_verification: Settings | None = Field(
        None, description="Require candidate behavior checks using a local characterization dataset or original capture.",
    )
    characterization: Options | None = Field(
        None, description="Capture original-code behavior before migration using these options.",
    )
    code: Utf8Text = Field(..., description="The source code to migrate", min_length=1, max_length=50_000)
    language: Literal["python", "javascript"] = Field(...)
    repo_id: Utf8Text | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="Optional: ID of a previously indexed repo (via POST /index). "
                    "When provided, similar code from that repo is retrieved and "
                    "passed to the migration agent as context.",
    )
    tests: Utf8Text | None = Field(
        None,
        max_length=100_000,
        description=(
            "Optional test file. If given, the migrated code is run against it in a sandbox. "
            "Python: unittest, saved as test_solution.py, import with `from solution import ...`. "
            "JavaScript: node:test, saved as solution.test.js, import with `require('./solution')`."
        ),
    )


class Verification(BaseModel):
    status: Literal["verified", "failed", "timeout", "error", "skipped"]
    tests_run: int | None = None
    tests_failed: int | None = None
    duration_s: float | None = None
    output: str = ""


class MigrationEvidence(BaseModel):
    source_sha256: str
    migrated_sha256: str
    original_findings: list[Finding]
    resolved_findings: list[Finding]
    remaining_findings: list[Finding]
    introduced_findings: list[Finding]
    syntax_valid: bool | None
    reviewer_verdict: str | None
    unit_test_status: str
    characterization_status: str
    characterization_id: str | None
    characterization_cases: int
    differential_status: str
    match_rate: float | None
    holdout_status: str
    remaining_counterexamples: int
    candidate_attempts: int
    repair_attempts: int
    llm_request_count: int
    duration_s: float
    limitations: tuple[str, ...]
    final_decision: str


class MigrateResponse(BaseModel):
    language: str
    original_code: str
    final_code: str
    explanation: str
    findings_fixed: int
    revisions: int
    verified: bool = False
    verification: Verification
    findings_before: int = 0
    findings_after: int | None = None
    resolved_findings: list[Finding] = Field(default_factory=list)
    remaining_findings: list[Finding] = Field(default_factory=list)
    introduced_findings: list[Finding] = Field(default_factory=list)
    syntax_valid: bool | None = None
    syntax_errors: list[str] = Field(default_factory=list)
    migration_status: Literal["no_changes", "completed", "needs_review", "failed"]
    reviewer_verdict: Literal["approve", "revise"] | None = None
    first_attempt_verdict: Literal["approve", "revise"] | None = None
    attempt_count: int = 0
    repair_count: int = 0
    selected_attempt: int | None = None
    failure_reason: str | None = None
    llm_request_count: int = 0
    migration_duration_s: float = 0
    characterization: Dataset | None = None
    differential: Report | None = None
    repair_history: tuple[Attempt, ...] = ()
    evidence: MigrationEvidence | None = None
    infrastructure_failure: bool = False
