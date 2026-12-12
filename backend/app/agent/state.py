from dataclasses import dataclass
from typing import Literal, TypedDict

from app.analyzer.validation import Validation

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

    def rank(self) -> tuple:
        validation = self.validation
        return (
            validation is not None and validation.syntax_valid is True,
            self.verdict == "approve",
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
