from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypedDict

from app.analyzer.validation import Validation
from app.differential.models import Attempt, Report
from app.differential.reference import Reference

MigrationStatus = Literal["no_changes", "completed", "needs_review", "failed"]
Verdict = Literal["approve", "revise"]


@dataclass
class Candidate:
    code: str
    attempt: int
    validation: Validation | None = None
    verdict: Verdict | None = None
    critique: str = ""
    verification: dict | None = None
    failure: str = ""
    differential: Report | None = None
    repair_trigger: str | None = None
    seeded: bool = False
    interface_changes: tuple[str, ...] = ()

    def rank(self) -> tuple:
        validation = self.validation
        return (
            validation is not None and validation.syntax_valid is True,
            self.verdict == "approve",
            self.differential is not None and self.differential.status == "equivalent_on_tested_inputs",
            self.differential.matched_cases if self.differential else 0,
            self.verification is not None and self.verification["status"] in ("verified", "failed", "timeout"),
            validation.fixed if validation else 0,
            -len(validation.introduced) if validation else 0,
            self.attempt,
        )


class MigrationState(TypedDict, total=False):
    source_code: str
    language: str
    findings: list[dict]
    repo_id: str
    tests: str | None
    context: str
    max_attempts: int
    attempt_count: int
    llm_request_count: int
    candidate: Candidate
    best: Candidate
    first_attempt_verdict: Verdict | None
    infrastructure_failure: str
    migration_status: MigrationStatus
    final_code: str
    explanation: str
    revision_count: int
    failure_reason: str | None
    reference: Reference
    sandbox_deadline: float
    history: tuple[Attempt, ...]
    next_trigger: str
    terminal_reason: str
    initial_candidate: str
    max_llm_calls: int
    dependency_context: str
    rag_exclude: frozenset[str]
    check_repository_interface: Callable[[str], tuple[str, ...]]
    benchmark_without_static: bool
    benchmark_without_critique: bool
    benchmark_without_counterexamples: bool
    repository_repair: str
    previous_repository_candidate: str


@dataclass(frozen=True)
class AttemptEvidence:
    history: Attempt
    code: str
    validation: Validation | None
    differential: Report | None
