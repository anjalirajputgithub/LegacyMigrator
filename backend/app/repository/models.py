"""Local repository request and evidence contracts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.schemas import Finding, Utf8Text


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceFile(Model):
    path: str = Field(min_length=1, max_length=240)
    content: Utf8Text = Field(max_length=130_000)


class RepositoryUpload(Model):
    files: list[SourceFile] = Field(min_length=1, max_length=120)


class Excluded(Model):
    path: str
    reason: str


class FileAnalysis(Model):
    path: str
    language: Literal["python", "javascript"] | None = None
    kind: Literal["source", "test", "package", "manifest", "asset", "unsupported"]
    findings: tuple[Finding, ...] = ()
    semantic_review: tuple[str, ...] = ()
    exports: dict[str, str] = Field(default_factory=dict)
    module_format: Literal["esm", "commonjs", "script", "mixed"] | None = None
    syntax_valid: bool = True


class Edge(Model):
    source: str
    reference: str
    target: str | None = None
    import_type: str
    symbols: tuple[str, ...] = ()
    bindings: tuple[str, ...] = ()
    line: int
    status: Literal["local", "stdlib", "external", "unresolved", "dynamic"]
    reason: str | None = None


class Impact(Model):
    path: str
    direct_dependents: tuple[str, ...]
    transitive_dependents: tuple[str, ...]
    cycle: bool
    risk: Literal["high", "medium", "low"]
    reasons: tuple[str, ...]


class Analysis(Model):
    repository_id: str
    source_sha256: str
    total_files: int
    supported_source_files: int
    files_requiring_migration: tuple[str, ...]
    files_without_detected_issues: tuple[str, ...]
    unsupported_files: tuple[str, ...]
    excluded: tuple[Excluded, ...]
    files: tuple[FileAnalysis, ...]
    dependencies: tuple[Edge, ...]
    impacts: tuple[Impact, ...]
    findings_by_language: dict[str, int]
    findings_by_rule: dict[str, int]
    findings_by_severity: dict[str, int]
    manifests: tuple[str, ...]
    duration_s: float


class Batch(Model):
    id: int
    files: tuple[str, ...]
    migrate: tuple[str, ...]
    depends_on: tuple[int, ...]
    cyclic: bool


class Plan(Model):
    schema_version: Literal[1] = 1
    repository_id: str
    source_sha256: str
    plan_id: str
    batches: tuple[Batch, ...]
    order: tuple[str, ...]
    parallel_layers: tuple[tuple[int, ...], ...]
    migration_files: tuple[str, ...]
    affected_files: tuple[str, ...]
    cycles: tuple[tuple[str, ...], ...]
    dependencies: tuple[Edge, ...]
    impacts: tuple[Impact, ...]
    workload: dict[str, int]
    required_verification: tuple[str, ...]
    warnings: tuple[str, ...]


class PlanRequest(Model):
    repository_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class MigrationOptions(Model):
    automatic_characterization: bool = True
    differential_verification: bool = True
    repository_tests: bool = True
    verification_policy: Literal["available", "required"] = "required"
    auto_repair: bool = True
    use_rag: bool = False
    max_files: int = Field(12, ge=1, le=40)
    max_candidate_attempts: int = Field(2, ge=1, le=4)
    max_repository_repairs: int = Field(1, ge=0, le=3)
    max_llm_requests: int = Field(24, ge=1, le=80)
    max_execution_s: float = Field(120, ge=2, le=300, allow_inf_nan=False)
    max_context_chars: int = Field(4600, ge=128, le=8000)
    max_differential_cases: int = Field(12, ge=1, le=32)


class MigrationRequest(PlanRequest):
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    options: MigrationOptions = Field(default_factory=MigrationOptions)


class FileOutcome(Model):
    path: str
    status: Literal["migrated", "unchanged", "failed", "needs_review", "unsupported", "blocked", "infrastructure_error"]
    detail: str
    findings_before: int = 0
    findings_after: int | None = None
    resolved_findings: tuple[Finding, ...] = ()
    remaining_findings: tuple[Finding, ...] = ()
    syntax_valid: bool | None = None
    reviewer_verdict: str | None = None
    interface_changes: tuple[str, ...] = ()
    llm_requests: int = 0
    file_verification: str | None = None
    syntax_errors: tuple[str, ...] = ()
    file_repair_attempts: int = 0


class Verification(Model):
    status: Literal["verified_on_tested_behaviour", "regression_detected", "partial", "unsupported", "error", "skipped"]
    tests: dict[str, dict] = Field(default_factory=dict)
    entrypoints: dict[str, dict] = Field(default_factory=dict)
    issues: tuple[str, ...] = ()
    comparisons: int = 0
    regressions: int = 0
    heldout_failed: bool = False
    infrastructure_errors: int = 0
    covered_files: tuple[str, ...] = ()
    counterexamples: tuple[dict, ...] = ()
    duration_s: float = 0


class Report(Model):
    repository_id: str
    run_id: str
    source_sha256: str
    candidate_sha256: str
    status: Literal["no_changes", "completed", "partial", "needs_review", "failed"]
    analysis: Analysis
    plan: Plan
    files: tuple[FileOutcome, ...]
    modified_files: tuple[str, ...]
    unchanged_files: tuple[str, ...]
    verification: Verification
    repair_history: tuple[dict, ...]
    limitations: tuple[str, ...]
    duration_s: float
    llm_requests: int
    artifacts: dict[str, str]
    characterization_counts: dict[str, int] = Field(default_factory=dict)
    comparison_counts: dict[str, int] = Field(default_factory=dict)
    file_repair_attempts: int = 0
    repository_repair_attempts: int = 0
    remaining_repair_budget: int = 0
    termination_reason: str = ""
    repair_stop_reason: str = ""
    proposal_origin: Literal["autonomous", "controlled_seed"] = "autonomous"
