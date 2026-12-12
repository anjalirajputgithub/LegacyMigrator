"""One shared budget drives deterministic validation, review and sandbox repair."""

from dataclasses import replace
import logging
import os
import re

from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, END
from pydantic import BaseModel, Field

from app.agent.state import Candidate, MigrationState, Verdict
from app.agent.llm import get_llm
from app.agent.prompt import (
    PROPOSE_SYSTEM_PROMPT, REPAIR_SYSTEM_PROMPT, CRITIQUE_SYSTEM_PROMPT,
    format_findings, prompt_data,
)
from app.analyzer.validation import SyntaxCheckUnavailable, check_syntax, compare_findings, migration_findings
from app.diagnostics import safe_diagnostic
from app.rag.retrieve import retrieve_context, format_context
from app.sandbox.verify import skipped_verification, verify_migration

logger = logging.getLogger("migration_agent")
DEFAULT_ATTEMPTS = 3
MAX_REVISIONS = DEFAULT_ATTEMPTS  # compatibility with the original default-policy test
MAX_CANDIDATE_CHARS = 50_000


def _attempt_budget() -> int:
    try:
        attempts = int(os.environ.get("MIGRATION_MAX_ATTEMPTS", DEFAULT_ATTEMPTS))
    except ValueError:
        attempts = DEFAULT_ATTEMPTS
    return max(1, min(attempts, 10))


def _extract_code_block(text: str) -> str:
    # Match a complete outer fence, preserving literal backticks inside source.
    match = re.fullmatch(r"[ \t]*```[^\r\n]*\r?\n(.*?)\r?\n```[ \t]*", text.strip(), re.DOTALL)
    return match.group(1) if match else text.strip("\r\n")


class CritiqueResult(BaseModel):
    verdict: Verdict
    critique: str = Field(max_length=4_000)


def retrieve_node(state: MigrationState) -> dict:
    updates = {
        "context": "", "attempt_count": 0, "llm_request_count": 0,
        "max_attempts": state.get("max_attempts") or _attempt_budget(),
    }
    if state.get("repo_id"):
        try:
            updates["context"] = format_context(retrieve_context(state["repo_id"], state["source_code"]))
        except Exception:
            logger.warning("Context retrieval failed, continuing without repository context.")
    return updates


def _messages(system: str, state: MigrationState, **fields) -> list:
    return [SystemMessage(content=system), HumanMessage(content=prompt_data(
        language=state["language"], original_source=state["source_code"],
        findings=format_findings(state["findings"]), repository_context=state["context"], **fields,
    ))]


def _generate(state: MigrationState, instructions: str, **feedback) -> dict:
    attempt = state["attempt_count"] + 1
    updates = {"attempt_count": attempt}
    try:
        llm = get_llm()
        messages = _messages(instructions, state, **feedback)
        updates["llm_request_count"] = state["llm_request_count"] + 1
        response = llm.invoke(messages)
    except Exception:
        logger.warning("Migration model request failed.")
        return {**updates, "infrastructure_failure": "Migration model unavailable or request failed."}

    code = _extract_code_block(response.content) if isinstance(response.content, str) else ""
    try:
        code.encode("utf-8")
    except UnicodeEncodeError:
        return {**updates, "candidate": Candidate("", attempt, failure="Candidate contained invalid text.")}
    if not code.strip() or len(code) > MAX_CANDIDATE_CHARS:
        return {**updates, "candidate": Candidate("", attempt, failure="Candidate was empty or too large.")}
    return {**updates, "candidate": Candidate(code, attempt)}


def propose_node(state: MigrationState) -> dict:
    return _generate(state, PROPOSE_SYSTEM_PROMPT)


def repair_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    validation = candidate.validation
    return _generate(
        state, REPAIR_SYSTEM_PROMPT, previous_candidate=candidate.code,
        remaining_findings=format_findings(validation.remaining if validation else []),
        introduced_findings=format_findings(validation.introduced if validation else []),
        syntax_errors=validation.syntax_errors if validation else [],
        reviewer_critique=candidate.critique, failure_reason=candidate.failure,
        sandbox_output=(candidate.verification or {}).get("output", ""),
    )


def validate_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    if not candidate.code:
        return {}
    try:
        errors = check_syntax(candidate.code, state["language"])
        findings = migration_findings(candidate.code, state["language"])
    except SyntaxCheckUnavailable as error:
        return {"infrastructure_failure": str(error)}
    except RuntimeError:
        return {"infrastructure_failure": "Static analysis could not evaluate the candidate."}
    errors = [safe_diagnostic(error, 400) for error in errors]
    validation = compare_findings(state["findings"], findings, errors, not errors)
    reason = ""
    if errors:
        reason = "Candidate has invalid target-language syntax."
    elif validation.remaining or validation.introduced:
        reason = "Candidate has unresolved or newly introduced legacy patterns."
    return {"candidate": replace(candidate, validation=validation, failure=reason)}


def critique_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    updates = {}
    try:
        llm = get_llm().with_structured_output(CritiqueResult, method="json_mode")
        messages = _messages(CRITIQUE_SYSTEM_PROMPT, state, candidate_source=candidate.code)
        updates["llm_request_count"] = state["llm_request_count"] + 1
        result = llm.invoke(messages)
        if result.verdict not in ("approve", "revise"):
            raise ValueError("Invalid reviewer verdict")
        feedback = safe_diagnostic(result.critique, 2_000)
    except Exception:
        logger.warning("Migration review request failed.")
        return {**updates, "infrastructure_failure": "Migration reviewer unavailable or returned an invalid response."}

    updates["candidate"] = replace(
        candidate, verdict=result.verdict, critique=feedback,
        failure="Reviewer requested changes." if result.verdict == "revise" else "",
    )
    if candidate.attempt == 1:
        updates["first_attempt_verdict"] = result.verdict
    return updates


def verify_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    verification = verify_migration(state["language"], candidate.code, state.get("tests"))
    status = verification["status"]
    failure = {
        "failed": "Candidate failed the supplied tests.",
        "timeout": "Candidate exceeded the sandbox execution timeout.",
        "error": "Sandbox verification could not complete.",
    }.get(status, "")
    return {"candidate": replace(candidate, verification=verification, failure=failure)}


def remember_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    best = state.get("best")
    return {"best": candidate} if candidate.code and (best is None or candidate.rank() >= best.rank()) else {}


def route_after_remember(state: MigrationState) -> str:
    candidate = state["candidate"]
    if (not state.get("infrastructure_failure") and candidate.failure
            and (candidate.verification or {}).get("status") != "error"
            and state["attempt_count"] < state["max_attempts"]):
        return "repair"
    return "finalize"


def finalize_node(state: MigrationState) -> dict:
    best = state.get("best")
    infra = state.get("infrastructure_failure")
    reason = infra or (best.failure if best else state.get("candidate", Candidate("", 0)).failure)
    valid = best is not None and best.validation is not None and best.validation.syntax_valid is True
    if valid and best.verdict == "approve" and not reason:
        status = "completed"
        explanation = best.critique or "Candidate passed deterministic validation and reviewer approval."
    elif best and (valid or best.validation is None):
        status = "needs_review"
        explanation = "Candidate retained for manual review."
    else:
        status = "failed"
        explanation = "No syntactically valid migration candidate was produced."
    return {
        "migration_status": status, "final_code": best.code if best else state["source_code"],
        "explanation": explanation, "revision_count": state["attempt_count"],
        "failure_reason": reason or None,
    }


def build_graph():
    graph = StateGraph(MigrationState)
    for name, node in (
        ("retrieve", retrieve_node), ("propose", propose_node), ("validate", validate_node),
        ("critique", critique_node), ("verify", verify_node), ("remember", remember_node),
        ("repair", repair_node), ("finalize", finalize_node),
    ):
        graph.add_node(name, node)

    graph.set_entry_point("retrieve")
    graph.add_edge("retrieve", "propose")
    for name in ("propose", "repair"):
        graph.add_conditional_edges(
            name, lambda state: ("remember" if state.get("candidate") else "finalize")
            if state.get("infrastructure_failure") else "validate",
            ["remember", "finalize", "validate"],
        )
    graph.add_conditional_edges(
        "validate", lambda state: "remember" if state.get("infrastructure_failure") or state["candidate"].failure
        else "critique", ["remember", "critique"],
    )
    graph.add_conditional_edges(
        "critique", lambda state: "remember" if state.get("infrastructure_failure") or state["candidate"].failure
        else "verify", ["remember", "verify"],
    )
    graph.add_edge("verify", "remember")
    graph.add_conditional_edges("remember", route_after_remember, ["repair", "finalize"])
    graph.add_edge("finalize", END)
    return graph.compile()


migration_graph = build_graph()


def run_migration(source_code: str, language: str, findings: list[dict],
                  repo_id: str | None = None, tests: str | None = None) -> dict:
    max_attempts = _attempt_budget()
    result = migration_graph.invoke(
        {"source_code": source_code, "language": language, "findings": findings,
         "repo_id": repo_id or "", "tests": tests, "max_attempts": max_attempts},
        config={"recursion_limit": 6 * max_attempts + 4},
    )
    best = result.get("best")
    validation = best.validation if best else None
    return {
        "final_code": result["final_code"], "explanation": result["explanation"],
        "revisions": result["revision_count"], "migration_status": result["migration_status"],
        "failure_reason": result["failure_reason"],
        "attempt_count": result["attempt_count"], "repair_count": max(0, result["attempt_count"] - 1),
        "llm_request_count": result["llm_request_count"],
        "selected_attempt": best.attempt if best else None,
        "reviewer_verdict": best.verdict if best else None,
        "first_attempt_verdict": result.get("first_attempt_verdict"),
        "findings_before": len(findings), "findings_after": validation.after if validation else None,
        "findings_fixed": validation.fixed if validation else 0,
        "remaining_findings": validation.remaining if validation else [],
        "introduced_findings": validation.introduced if validation else [],
        "syntax_valid": validation.syntax_valid if validation else None,
        "syntax_errors": validation.syntax_errors if validation else [],
        "verification": best.verification if best and best.verification else skipped_verification(
            "No selected candidate reached sandbox verification."
        ),
    }
