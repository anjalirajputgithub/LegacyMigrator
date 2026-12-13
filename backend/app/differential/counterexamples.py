"""Select bounded, representative regression evidence."""

import json

from app.differential.models import CaseResult, Counterexample, Settings


def _shape(observation):
    if not observation:
        return None
    if observation.exception:
        return ("raised", observation.exception.category)
    return ("returned", observation.result.type)


def select(cases: tuple[CaseResult, ...], settings: Settings, *, for_repair=False) -> tuple[Counterexample, ...]:
    priority = {"exit_behavior_mismatch": 0, "missing_entrypoint": 1, "exception_outcome_mismatch": 2}
    chosen, seen = [], set()
    for case in sorted(cases, key=lambda row: priority.get(row.difference.category, 3) if row.difference else 4):
        if case.status != "mismatched" or (for_repair and case.partition != "visible"):
            continue
        key = (case.function, case.difference.category, case.difference.path, _shape(case.expected), _shape(case.actual))
        if key in seen:
            continue
        example = Counterexample(
            case_id=case.case_id, function=case.function, arguments=case.arguments, expected=case.expected,
            actual=case.actual, difference=case.difference, partition=case.partition,
            original_exit_code=case.original_exit_code, candidate_exit_code=case.candidate_exit_code,
        )
        if for_repair:
            candidate = [row.model_dump(mode="json") for row in (*chosen, example)]
            # Match the graph's serialization and keep results exact. Oversized
            # observations remain visible in API evidence, rather than being altered.
            if len(json.dumps(candidate, ensure_ascii=True).encode()) > settings.max_feedback_bytes:
                continue
        chosen.append(example)
        seen.add(key)
        if len(chosen) == settings.max_counterexamples:
            break
    return tuple(chosen)
