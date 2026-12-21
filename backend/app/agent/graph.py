"""One shared budget drives deterministic validation, review and sandbox repair."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
import json
import logging
import os
import re
from time import monotonic

from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, END
from pydantic import BaseModel, ConfigDict, Field

from app.agent.experiment import experiment
from app.agent.state import AttemptEvidence, Candidate, MigrationState, Verdict
from app.agent.llm import get_llm, provider_failure
from app.agent.prompt import (
    PROPOSE_SYSTEM_PROMPT, REPAIR_SYSTEM_PROMPT, CRITIQUE_SYSTEM_PROMPT,
    format_findings, prompt_data,
)
from app.execution import checkpoint
from app.analyzer.validation import SyntaxCheckUnavailable, check_syntax, compare_findings, migration_findings
from app.diagnostics import safe_diagnostic
from app.differential.counterexamples import select
from app.differential.models import Attempt
from app.differential.reference import Reference
from app.differential.service import verify_candidate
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
    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    critique: str = Field(max_length=4_000)


def retrieve_node(state: MigrationState) -> dict:
    updates = {
        "context": "", "attempt_count": 0, "llm_request_count": state.get("llm_request_count", 0),
        "max_attempts": state.get("max_attempts") or _attempt_budget(),
    }
    if state.get("repo_id"):
        try:
            hits = retrieve_context(state["repo_id"], state["source_code"])
            updates["context"] = format_context([hit for hit in hits if hit.get("file_path") not in state.get("rag_exclude", ())])
        except Exception:
            logger.warning("Context retrieval failed, continuing without repository context.")
    return updates


def _messages(system: str, state: MigrationState, **fields) -> list:
    dependency_context = ({"dependency_context": state["dependency_context"]}
                          if state.get("dependency_context") else {})
    static_context = {} if state.get("benchmark_without_static") else {"findings": format_findings(state["findings"])}
    return [SystemMessage(content=system), HumanMessage(content=prompt_data(
        language=state["language"], original_source=state["source_code"],
        **static_context, **dependency_context, repository_context=state["context"], **fields,
    ))]


def _budget_failure(state: MigrationState) -> str | None:
    if state.get("max_llm_calls") is not None and state["llm_request_count"] >= state["max_llm_calls"]:
        return "The global model request budget was exhausted."
    if "sandbox_deadline" in state and monotonic() >= state["sandbox_deadline"]:
        return "The global sandbox deadline expired."
    return None


def _model(state: MigrationState):
    if "sandbox_deadline" in state:
        return get_llm(timeout=min(30, state["sandbox_deadline"] - monotonic()))
    return get_llm()


def _generate(state: MigrationState, instructions: str, **feedback) -> dict:
    checkpoint("candidate_generation", repair=bool(feedback))
    if reason := _budget_failure(state):
        return {"infrastructure_failure": reason}
    attempt = state["attempt_count"] + 1
    updates = {"attempt_count": attempt}
    try:
        llm = _model(state)
        messages = _messages(instructions, state, **feedback)
        updates["llm_request_count"] = state["llm_request_count"] + 1
        response = llm.invoke(messages)
    except Exception as error:
        logger.warning("Migration model request failed.")
        reason = provider_failure(error) or "Migration model unavailable or request failed."
        if state.get("reference"):
            updates["candidate"] = Candidate("", attempt, failure=reason, repair_trigger=state.get("next_trigger"))
        return {**updates, "infrastructure_failure": reason}

    code = _extract_code_block(response.content) if isinstance(response.content, str) else ""
    try:
        code.encode("utf-8")
    except UnicodeEncodeError:
        return {**updates, "candidate": Candidate("", attempt, failure="Candidate contained invalid text.", repair_trigger=state.get("next_trigger"))}
    if not code.strip() or len(code) > MAX_CANDIDATE_CHARS:
        return {**updates, "candidate": Candidate("", attempt, failure="Candidate was empty or too large.", repair_trigger=state.get("next_trigger"))}
    return {**updates, "candidate": Candidate(code, attempt, repair_trigger=state.get("next_trigger"))}


def propose_node(state: MigrationState) -> dict:
    if "initial_candidate" in state:
        return {"attempt_count": 1, "candidate": Candidate(state["initial_candidate"], 1, seeded=True)}
    if state.get("repository_repair"):
        return _generate(state, REPAIR_SYSTEM_PROMPT,
                         previous_candidate=state["previous_repository_candidate"],
                         repository_verification_feedback=state["repository_repair"])
    return _generate(state, PROPOSE_SYSTEM_PROMPT)


def _repair_feedback(state: MigrationState) -> dict:
    candidate = state["candidate"]
    validation = candidate.validation
    feedback = {
        "remaining_findings": format_findings(validation.remaining if validation else []),
        "introduced_findings": format_findings(validation.introduced if validation else []),
        "syntax_errors": validation.syntax_errors if validation else [],
        "reviewer_critique": candidate.critique, "failure_reason": candidate.failure,
        "sandbox_output": (candidate.verification or {}).get("output", ""),
    }
    if state.get("benchmark_without_static"):
        feedback.pop("remaining_findings")
        feedback.pop("introduced_findings")
    if candidate.interface_changes:
        feedback["interface_changes"] = candidate.interface_changes
    reference = state.get("reference")
    if reference:
        limit = reference.settings.max_feedback_bytes
        bounded = {
            "remaining_candidate_attempts": state["max_attempts"] - state["attempt_count"],
            "remaining_llm_calls": reference.settings.max_llm_calls - state["llm_request_count"],
            "failure_reason": candidate.failure[:120],
            "differential_counterexamples": [],
        }
        evidence = select(candidate.differential.cases, reference.settings, for_repair=True) if candidate.differential else ()
        for example in evidence:
            data = [*bounded["differential_counterexamples"], example.model_dump(mode="json")]
            if len(json.dumps({**bounded, "differential_counterexamples": data}, ensure_ascii=True)) <= limit:
                bounded["differential_counterexamples"] = data
        for name, value in feedback.items():
            if name in bounded:
                continue
            if len(json.dumps({**bounded, name: value}, ensure_ascii=True)) <= limit:
                bounded[name] = value
        feedback = bounded
    return feedback


def repair_node(state: MigrationState) -> dict:
    feedback = _repair_feedback(state)
    if state.get("repository_repair"):
        feedback["repository_verification_feedback"] = state["repository_repair"]
    return _generate(state, REPAIR_SYSTEM_PROMPT, previous_candidate=state["candidate"].code, **feedback)


def validate_node(state: MigrationState) -> dict:
    checkpoint("candidate_validation")
    candidate = state["candidate"]
    if not candidate.code:
        return {}
    try:
        errors = check_syntax(candidate.code, state["language"])
        findings = migration_findings(candidate.code, state["language"])
        check_interface = state.get("check_repository_interface")
        changes = check_interface(candidate.code) if check_interface and not errors else ()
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
    elif changes:
        reason = "Public interface or import compatibility requires review."
    return {"candidate": replace(candidate, validation=validation, failure=reason, interface_changes=changes)}


def critique_node(state: MigrationState) -> dict:
    if state.get("benchmark_without_critique"):
        return {}
    checkpoint("candidate_review")
    if reason := _budget_failure(state):
        return {"infrastructure_failure": reason}
    candidate = state["candidate"]
    updates = {}
    try:
        llm = _model(state).with_structured_output(CritiqueResult, method="json_mode")
        messages = _messages(CRITIQUE_SYSTEM_PROMPT, state, candidate_source=candidate.code)
        updates["llm_request_count"] = state["llm_request_count"] + 1
        result = llm.invoke(messages)
        if result.verdict not in ("approve", "revise"):
            raise ValueError("Invalid reviewer verdict")
        feedback = safe_diagnostic(result.critique, 2_000)
    except Exception as error:
        logger.warning("Migration review request failed.")
        reason = provider_failure(error) or "Migration reviewer unavailable or returned an invalid response."
        return {**updates, "infrastructure_failure": reason}

    updates["candidate"] = replace(
        candidate, verdict=result.verdict, critique=feedback,
        failure="Reviewer requested changes." if result.verdict == "revise" else "",
    )
    if candidate.attempt == 1:
        updates["first_attempt_verdict"] = result.verdict
    return updates


def verify_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    options = {}
    if "sandbox_deadline" in state:
        remaining = state["sandbox_deadline"] - monotonic()
        if remaining <= 0:
            return {"infrastructure_failure": "The global sandbox deadline expired."}
        options["timeout_s"] = remaining
    verification = verify_migration(state["language"], candidate.code, state.get("tests"), **options)
    status = verification["status"]
    failure = {
        "failed": "Candidate failed the supplied tests.",
        "timeout": "Candidate exceeded the sandbox execution timeout.",
        "error": "Sandbox verification could not complete.",
    }.get(status, "")
    return {"candidate": replace(candidate, verification=verification, failure=failure)}


def differential_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    report = verify_candidate(state["reference"], candidate.code, deadline=state["sandbox_deadline"])
    updates = {"candidate": replace(candidate, differential=report, failure={
        "regression_detected": "Differential verification detected a behavioral regression.",
        "equivalent_on_tested_inputs": (
            "The controlled initial candidate produced no regression and received no model review."
            if candidate.seeded else ""
        ),
    }.get(report.status, "Required differential verification was incomplete."))}
    if report.holdout.status == "failed":
        updates["terminal_reason"] = "The candidate failed independent held-out verification."
    elif report.infrastructure_errors:
        updates["infrastructure_failure"] = "Differential sandbox infrastructure could not complete verification."
    return updates


def remember_node(state: MigrationState) -> dict:
    candidate = state["candidate"]
    best = state.get("best")
    updates = {"best": candidate} if candidate.code and (best is None or candidate.rank() >= best.rank()) else {}
    if state.get("reference"):
        report = candidate.differential
        history = state.get("history", ())
        if not history or history[-1].attempt != candidate.attempt:
            updates["history"] = (*history, Attempt(
                attempt=candidate.attempt, proposal_origin="controlled_seed" if candidate.seeded else "llm",
                reviewer_verdict=candidate.verdict,
                syntax_valid=candidate.validation.syntax_valid if candidate.validation else None,
                unit_test_status=(candidate.verification or {}).get("status"),
                differential_status=report.status if report else None,
                holdout_status=report.holdout.status if report else None,
                matched_cases=report.matched_cases if report else 0,
                mismatched_cases=report.mismatched_cases if report else 0,
                infrastructure_errors=report.infrastructure_errors if report else 0,
                unsupported_cases=report.unsupported_cases if report else 0,
                skipped_cases=report.skipped_cases if report else 0,
                executed_cases=report.executed_cases if report else 0,
                differential_duration_s=report.duration_s if report else 0,
                repair_trigger=candidate.repair_trigger,
                failure_reason=state.get("terminal_reason") or state.get("infrastructure_failure") or candidate.failure or None,
            ))
        updates["next_trigger"] = "differential" if report else "static_review_or_unit_tests"
    return updates


def route_after_remember(state: MigrationState) -> str:
    candidate = state["candidate"]
    if (state.get("infrastructure_failure") or state.get("terminal_reason") or not candidate.failure
            or (candidate.verification or {}).get("status") == "error"
            or state["attempt_count"] >= state["max_attempts"]):
        return "finalize"
    calls_needed = 1 if state.get("benchmark_without_critique") else 2
    if state.get("max_llm_calls") is not None and state["llm_request_count"] + calls_needed > state["max_llm_calls"]:
        return "finalize"
    if "sandbox_deadline" in state and monotonic() >= state["sandbox_deadline"]:
        return "finalize"
    reference = state.get("reference")
    if reference and (
        not reference.settings.auto_repair or monotonic() >= state["sandbox_deadline"]
        or state["llm_request_count"] + calls_needed > reference.settings.max_llm_calls
        or (candidate.differential and (
            state.get("benchmark_without_counterexamples") or candidate.differential.status != "regression_detected"
            or not _repair_feedback(state)["differential_counterexamples"]
        ))
    ):
        return "finalize"
    return "repair"


def finalize_node(state: MigrationState) -> dict:
    best = state.get("best")
    infra = state.get("terminal_reason") or state.get("infrastructure_failure")
    reason = infra or (best.failure if best else state.get("candidate", Candidate("", 0)).failure)
    reference = state.get("reference")
    current = state.get("candidate")
    if reference and current and current.failure and not infra and reference.settings.auto_repair:
        if state["llm_request_count"] + 2 > reference.settings.max_llm_calls:
            reason = "The remaining model budget could not support another proposal and review."
        elif monotonic() >= state["sandbox_deadline"]:
            reason = "The global sandbox deadline expired before repair could continue."
    valid = best is not None and best.validation is not None and best.validation.syntax_valid is True
    differential_passed = best and best.differential and best.differential.status == "equivalent_on_tested_inputs"
    if reference and not differential_passed and not reason:
        reason = "Required differential verification did not pass."
    if (state.get("tests") or "").strip() and best and not reason:
        if (best.verification or {}).get("status") != "verified":
            reason = "Required unit-test verification did not pass."
    if valid and (best.verdict == "approve" or state.get("benchmark_without_critique")) and not reason:
        status = "completed"
        explanation = best.critique or ("Benchmark candidate passed applicable checks; reviewer disabled."
                                       if state.get("benchmark_without_critique") else
                                       "Candidate passed deterministic validation and reviewer approval.")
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
        ("differential", differential_node), ("repair", repair_node), ("finalize", finalize_node),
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
        else "verify" if state["candidate"].seeded else "critique", ["remember", "verify", "critique"],
    )
    graph.add_conditional_edges(
        "critique", lambda state: "remember" if state.get("infrastructure_failure") or state["candidate"].failure
        else "verify", ["remember", "verify"],
    )
    graph.add_conditional_edges(
        "verify", lambda state: "differential" if state.get("reference") and not state.get("infrastructure_failure")
        and not state["candidate"].failure else "remember", ["differential", "remember"],
    )
    graph.add_edge("differential", "remember")
    graph.add_conditional_edges("remember", route_after_remember, ["repair", "finalize"])
    graph.add_edge("finalize", END)
    return graph.compile()


migration_graph = build_graph()


def run_migration(source_code: str, language: str, findings: list[dict],
                  repo_id: str | None = None, tests: str | None = None, *,
                  reference: Reference | None = None, sandbox_deadline: float | None = None,
                  initial_llm_calls: int = 0, initial_candidate: str | None = None,
                  on_attempt: Callable[[AttemptEvidence], None] | None = None,
                  dependency_context: str = "", rag_exclude: frozenset[str] = frozenset(),
                  max_candidate_attempts: int | None = None, max_llm_calls: int | None = None,
                  repository_repair: str = "", previous_repository_candidate: str = "",
                  check_repository_interface: Callable[[str], tuple[str, ...]] | None = None) -> dict:
    max_attempts = max_candidate_attempts or (
        reference.settings.max_attempts if reference and reference.settings.max_attempts else _attempt_budget()
    )
    initial = {"source_code": source_code, "language": language, "findings": findings,
               "repo_id": repo_id or "", "tests": tests, "max_attempts": max_attempts}
    if variant := experiment.get():
        initial.update(benchmark_without_static=not variant.static_context,
                       benchmark_without_critique=not variant.critique,
                       benchmark_without_counterexamples=not variant.counterexample_repair)
    if sandbox_deadline is not None:
        initial["sandbox_deadline"] = sandbox_deadline
    if max_llm_calls is not None:
        initial["max_llm_calls"] = max_llm_calls
    if check_repository_interface is not None:
        initial["check_repository_interface"] = check_repository_interface
    if dependency_context or repository_repair or rag_exclude:
        initial.update(dependency_context=dependency_context, rag_exclude=rag_exclude,
                       repository_repair=repository_repair, previous_repository_candidate=previous_repository_candidate)
    if reference:
        initial.update(reference=reference, llm_request_count=initial_llm_calls,
                       max_llm_calls=reference.settings.max_llm_calls,
                       sandbox_deadline=sandbox_deadline or monotonic() + reference.settings.max_sandbox_s)
    if initial_candidate is not None:
        if (reference is None and not dependency_context) or not initial_candidate.strip() or len(initial_candidate) > MAX_CANDIDATE_CHARS:
            raise ValueError("A controlled initial candidate requires bounded source and a differential reference.")
        initial_candidate.encode("utf-8")
        initial["initial_candidate"] = initial_candidate
    config = {"recursion_limit": 7 * max_attempts + 5}
    if on_attempt is None:
        result = migration_graph.invoke(initial, config=config)
    else:
        reported = 0
        for result in migration_graph.stream(initial, config=config, stream_mode="values"):
            history = result.get("history", ())
            if len(history) <= reported:
                continue
            reported = len(history)
            candidate = result["candidate"]
            on_attempt(deepcopy(AttemptEvidence(history[-1], candidate.code, candidate.validation, candidate.differential)))
    best = result.get("best")
    validation = best.validation if best else None
    report = best.differential if best else None
    if reference and report is None:
        report = verify_candidate(reference, result["final_code"], deadline=0).model_copy(update={"status": "skipped"})
    return {
        "infrastructure_failure": bool(result.get("infrastructure_failure")),
        "differential": report, "repair_history": result.get("history", ()),
        "resolved_findings": validation.resolved if validation else [],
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
