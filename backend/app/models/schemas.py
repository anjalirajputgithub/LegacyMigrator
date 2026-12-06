"""
Pydantic models define the API's request/response "shape". This is what
gives you automatic validation (e.g. reject requests missing 'code') and
automatic docs at /docs -- you get both for free just by declaring types
here.
"""

from typing import Literal
from pydantic import BaseModel, Field


class AnalyzeRequest(BaseModel):
    code: str = Field(..., description="The source code to analyze", min_length=1)
    language: Literal["python", "javascript"] = Field(
        ..., description="Which language grammar/rules to use"
    )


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

class MigrateRequest(BaseModel):
    code: str = Field(..., description="The source code to migrate", min_length=1)
    language: Literal["python", "javascript"] = Field(...)
    repo_id: str | None = Field(
        None,
        description="Optional: ID of a previously indexed repo (via POST /index). "
                    "When provided, similar code from that repo is retrieved and "
                    "passed to the migration agent as context.",
    )
    tests: str | None = Field(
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

class MigrateResponse(BaseModel):
    language: str
    original_code: str
    final_code: str
    explanation: str
    findings_fixed: int
    revisions: int
    verified: bool = False
    verification: Verification