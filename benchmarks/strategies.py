"""Groq experiment variants sharing model settings and a durable request cap."""
from contextlib import contextmanager
import json
from time import monotonic
from unittest.mock import patch

from groq import RateLimitError
from langchain_core.messages import HumanMessage, SystemMessage

from app.agent import graph
from app.agent.experiment import Experiment, experiment
from app.agent.llm import get_llm
from app.agent.prompt import (
    CRITIQUE_SYSTEM_PROMPT, PROPOSE_SYSTEM_PROMPT, REPAIR_SYSTEM_PROMPT, format_findings, prompt_data,
)
from app.analyzer.validation import migration_findings
from app.characterization.models import Options
from app.characterization.service import characterize
from app.differential.models import Settings
from app.differential.reference import prepare_reference
from app.rag.retrieve import format_context, index_files, retrieve_context
from app.repository.models import MigrationOptions
from app.repository.orchestrator import migrate_snapshot

from .evaluation import repository_inputs

STYLE = {
    "python": {"style_examples.py": "def sum_quantities(quantities):\n    return sum(quantities)\n\ndef normalize_label(label):\n    return label.strip().lower()\n"},
    "javascript": {"style_examples.cjs": "function normalizeLabel(label) { return label.trim().toLowerCase(); }\nmodule.exports = { normalizeLabel };\n"},
}


class GroqBudget:
    def __init__(self, ledger, key):
        self.ledger, self.key = ledger, key
        self.rate_limited = False
        self.rag_context_requests = 0

    def model(self, *, timeout=30):
        return CountedModel(get_llm(timeout=timeout), self)

    def invoke(self, runnable, messages, structured):
        position = self.ledger.reserve(self.key)
        if json.loads(messages[-1].content).get("repository_context"):
            self.rag_context_requests += 1
        try:
            result = runnable.invoke(messages)
        except Exception as error:
            self.rate_limited |= isinstance(error, RateLimitError)
            raise
        raw = result["raw"] if structured else result
        usage = getattr(raw, "usage_metadata", None) or {}
        values = {key: usage[key] for key in ("input_tokens", "output_tokens") if type(usage.get(key)) is int}
        self.ledger.finish(position, values or None)
        if structured:
            if result["parsing_error"]:
                raise result["parsing_error"]
            return result["parsed"]
        return result


class CountedModel:
    def __init__(self, runnable, budget, structured=False):
        self.runnable, self.budget, self.structured = runnable, budget, structured

    def invoke(self, messages):
        return self.budget.invoke(self.runnable, messages, self.structured)

    def with_structured_output(self, schema, **kwargs):
        return CountedModel(self.runnable.with_structured_output(schema, include_raw=True, **kwargs), self.budget, True)


@contextmanager
def _variant(strategy, budget):
    token = experiment.set(Experiment(
        static_context=strategy != "D-no-static", critique=strategy != "D-no-critique",
        counterexample_repair=strategy != "D-no-repair",
    ))
    try:
        # The CLI is sequential and the patch is scoped to its private Python process.
        with patch.object(graph, "get_llm", budget.model):
            yield
    finally:
        experiment.reset(token)


def _index(case):
    identifier = f"benchmark-{case.id}"
    source = ({path: data.decode("utf-8") for path, data in repository_inputs(case)[0].files.items()}
              if len(case.source) > 1 else {**STYLE[case.language], **case.source})
    index_files(identifier, source)
    return identifier


def _messages(prompt, data):
    return [SystemMessage(content=prompt), HumanMessage(content=prompt_data(**data))]


def _baseline(case, strategy, budget, plan):
    repo_id = _index(case) if strategy == "C" else None
    candidate = dict(case.source)
    reviewed = []
    revised_count = 0
    for path in (plan.migration_files if plan else (case.entry,)):
        code = case.source[path]
        data = {"language": case.language, "original_source": code}
        if strategy in {"B", "C"}:
            data["findings"] = format_findings(migration_findings(code, case.language))
        if strategy == "C":
            data["repository_context"] = format_context(retrieve_context(repo_id, code))
        model = budget.model()
        response = model.invoke(_messages(PROPOSE_SYSTEM_PROMPT, data))
        proposed = graph._extract_code_block(response.content) if isinstance(response.content, str) else ""
        if not proposed.strip() or len(proposed) > graph.MAX_CANDIDATE_CHARS:
            return None, {"reason": "No bounded candidate was produced.", "manual_review": True}, None
        proposed.encode("utf-8")
        if strategy == "C":
            reviewer = model.with_structured_output(graph.CritiqueResult, method="json_mode")
            critique = reviewer.invoke(_messages(CRITIQUE_SYSTEM_PROMPT, {**data, "candidate_source": proposed}))
            reviewed.append(critique.verdict)
            if critique.verdict == "revise":
                response = model.invoke(_messages(REPAIR_SYSTEM_PROMPT, {
                    **data, "previous_candidate": proposed, "reviewer_critique": critique.critique,
                }))
                revised = graph._extract_code_block(response.content) if isinstance(response.content, str) else ""
                if revised.strip() and len(revised) <= graph.MAX_CANDIDATE_CHARS:
                    revised.encode("utf-8")
                    proposed = revised
                    revised_count += 1
        candidate[path] = proposed
    return candidate, {"manual_review": "revise" in reviewed, "reviewer_verdicts": reviewed, "critique_revisions": revised_count}, None


def migrate(case, strategy, budget, seed):
    repo = repository_inputs(case) if len(case.source) > 1 else None
    if strategy in {"A", "B", "C"}:
        return _baseline(case, strategy, budget, repo[2] if repo else None)
    with _variant(strategy, budget):
        if repo:
            options = MigrationOptions(use_rag=strategy != "D-no-rag")
            output = migrate_snapshot(*repo, options)
            evidence = output.report
            attempted = bool(evidence.repair_history)
            return {path: data.decode() for path, data in output.candidate.items()}, {
                "internal_status": evidence.status, "internal_verification": evidence.verification.status,
                "reason": evidence.termination_reason, "manual_review": evidence.status != "completed",
                "infrastructure_error": bool(evidence.verification.infrastructure_errors)
                or any(item.status == "infrastructure_error" for item in evidence.files),
                "repair_attempted": attempted,
                "internal_repair_passed": attempted and any(item["status"] == "accepted" for item in evidence.repair_history),
            }, output
        source = case.source[case.entry]
        findings = migration_findings(source, case.language)
        deadline = monotonic() + 120
        settings = Settings(max_attempts=3, max_llm_calls=6, holdout_seed=seed)
        options = Options(seed=seed, max_total_cases=settings.max_cases, max_duration_s=45)
        dataset = characterize(source, case.language, options, persist=False)
        reference = prepare_reference(dataset, dataset.source_sha256, case.language, "captured", settings)
        repo_id = _index(case) if strategy != "D-no-rag" else None
        result = graph.run_migration(source, case.language, findings, repo_id=repo_id, reference=reference,
                                     sandbox_deadline=deadline)
        report = result["differential"]
        repaired = {item.attempt for item in result["repair_history"] if item.repair_trigger == "differential"}
        chosen = result["selected_attempt"]
        return {case.entry: result["final_code"]} if chosen is not None else None, {
            "internal_status": result["migration_status"], "internal_verification": report.status,
            "manual_review": result["migration_status"] != "completed", "reason": result["failure_reason"],
            "infrastructure_error": result["infrastructure_failure"] or bool(report.infrastructure_errors),
            "repair_attempted": bool(repaired),
            "internal_repair_passed": chosen in repaired and report.status == "equivalent_on_tested_inputs",
        }, None


def request_allowance(case, strategy):
    """Start only trials that fit their fixed worst-case request allowance."""
    if strategy == "smoke":
        return 0
    if strategy.startswith("D"):
        return 24 if len(case.source) > 1 else 6
    count = len(repository_inputs(case)[2].migration_files) if len(case.source) > 1 else 1
    return count * (3 if strategy == "C" else 1)
