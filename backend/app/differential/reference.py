"""Validate Phase 6 datasets and fix a comparison plan before any agent call."""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re

from app.characterization.executor import validate_observation
from app.characterization.input_generator import acceptable, input_key
from app.characterization.models import Case, Dataset, case_identifier
from app.characterization.service import DEFAULT_DATA_DIR
from app.differential.models import Provenance, Settings

MAX_DATASET_BYTES = 1_500_000


class InvalidReference(ValueError):
    pass


class StaleReference(InvalidReference):
    pass


class ReferenceUnavailable(InvalidReference):
    pass


@dataclass(frozen=True)
class Reference:
    dataset: Dataset
    provenance: Provenance
    settings: Settings
    eligible_ids: frozenset[str]
    selected_ids: frozenset[str]
    holdout_ids: frozenset[str]


def load_dataset(identifier: str) -> Dataset:
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise InvalidReference("Invalid characterization identifier.")
    directory = Path(os.environ.get("CHARACTERIZATION_DATA_DIR") or DEFAULT_DATA_DIR)
    try:
        with (directory / f"{identifier}.json").open("rb") as stream:
            raw = stream.read(MAX_DATASET_BYTES + 1)
    except OSError:
        raise ReferenceUnavailable("The local characterization dataset could not be opened.") from None
    if len(raw) > MAX_DATASET_BYTES:
        raise InvalidReference("Characterization dataset exceeds its size limit.")
    try:
        document = json.loads(raw)
        if not isinstance(document, dict) or type(document.get("schema_version")) is not int or document["schema_version"] != 1:
            raise ValueError("Unrecognized schema")
        dataset = Dataset.model_validate(document)
    except (ValueError, RecursionError):
        raise InvalidReference("The local characterization dataset is malformed or uses an unsupported schema.") from None
    if dataset.dataset_id != identifier:
        raise InvalidReference("The saved dataset identifier does not match its file.")
    return dataset


def _validate(dataset, digest, language, provenance):
    if dataset.source_sha256 != digest:
        raise StaleReference("Characterization dataset is stale for this source.")
    if (dataset.language != language or dataset.schema_version != 1
            or (provenance == "external_dataset" and "schema_version" not in dataset.model_fields_set)):
        raise InvalidReference("Characterization language or schema version is incompatible.")
    expected_runtime = "python2.7" if language == "python" else "node"
    if dataset.runtime.id != expected_runtime or not dataset.runtime.image.strip() or len(dataset.runtime.image) > 255:
        raise InvalidReference("Original runtime metadata is missing or incompatible.")
    if (len(dataset.cases) > min(64, dataset.options.max_total_cases)
            or len(dataset.functions) > dataset.options.max_functions
            or len(dataset.cases) != dataset.generated_cases):
        raise InvalidReference("Characterization counts exceed their limits or are inconsistent.")
    try:
        if len(dataset.model_dump_json().encode("utf-8")) > MAX_DATASET_BYTES:
            raise InvalidReference("Characterization dataset exceeds its size limit.")
    except (ValueError, RecursionError) as error:
        if isinstance(error, InvalidReference):
            raise
        raise InvalidReference("Invalid dataset serialization.") from None

    functions = {f.name: f for f in dataset.functions if f.supported}
    known_functions = {f.name for f in dataset.functions}
    unsupported = tuple(f.name for f in dataset.functions if not f.supported)
    if (len(functions) != dataset.supported_functions
            or len(functions) != sum(f.supported for f in dataset.functions)
            or dataset.unsupported_functions != unsupported
            or any(f.parameter_count != len(f.parameters) for f in dataset.functions)):
        raise InvalidReference("Function metadata is inconsistent.")
    ids, eligible = set(), []
    per_function = defaultdict(int)
    for case in dataset.cases:
        function = functions.get(case.function)
        if not acceptable(case.arguments, dataset.options.max_input_bytes):
            raise InvalidReference("A characterization input violates the argument format or size.")
        identifier = case_identifier(digest, case.runtime, case.seed, case.function, input_key(case.arguments))
        if (case.id != identifier or case.id in ids or case.source_sha256 != digest
                or case.runtime != expected_runtime or case.seed != dataset.options.seed
                or case.function not in known_functions or not math.isfinite(case.duration_s) or case.duration_s < 0):
            raise InvalidReference("A case has invalid, inconsistent or duplicate metadata.")
        ids.add(case.id)
        per_function[case.function] += 1
        if per_function[case.function] > dataset.options.max_cases_per_function:
            raise InvalidReference("A function exceeds the characterization case limit.")
        if function:
            required = sum(p.default is None for p in function.parameters) if language == "python" else 0
            if not required <= len(case.arguments) <= len(function.parameters):
                raise InvalidReference("A case has an invalid argument count.")
        if case.status == "captured":
            if (not case.expected or not function or case.exit_code != 0 or not dataset.runtime.enabled
                    or case.executions != dataset.options.repeats or function.nondeterminism_risks):
                raise InvalidReference("A captured case lacks successful, deterministic original observations.")
            try:
                validate_observation(case.expected.model_dump())
            except (ValueError, RecursionError):
                raise InvalidReference("A captured observation violates the serialization protocol.") from None
            eligible.append(case)
        elif case.expected is not None:
            raise InvalidReference("An excluded case contains an expectation.")
    if len(eligible) != dataset.captured_cases:
        raise InvalidReference("Captured case count is inconsistent.")
    if dataset.nondeterministic_cases != sum(case.status == "nondeterministic" for case in dataset.cases):
        raise InvalidReference("Nondeterministic case count is inconsistent.")
    if dataset.status == "completed" and (
        unsupported or dataset.discovery_truncated or not eligible or len(eligible) != len(dataset.cases)
        or {case.function for case in eligible} != functions.keys()
    ):
        raise InvalidReference("The dataset claims complete capture despite missing original observations.")
    return eligible


def split_holdout(cases: list[Case], seed: int) -> frozenset[str]:
    groups: dict[str, list[Case]] = defaultdict(list)
    for case in cases:
        if case.strategy != "llm":
            groups[case.function].append(case)
    holdout = set()
    for group in groups.values():
        if len(group) < 4:
            continue
        category_sizes = {item.strategy: sum(other.strategy == item.strategy for other in group) for item in group}
        ordered = sorted(group, key=lambda c: (
            -category_sizes[c.strategy], sha256(f"{seed}:{c.id}".encode()).hexdigest(),
        ))
        remaining = dict(category_sizes)
        slots = len(group) // 4
        for case in ordered:
            if slots and remaining[case.strategy] > 1:
                holdout.add(case.id)
                remaining[case.strategy] -= 1
                slots -= 1
        # Preserve categories when possible, while still using an independent case
        # if every strategy only occurs once.
        if slots and slots == len(group) // 4:
            holdout.add(ordered[0].id)
    return frozenset(holdout)


def prepare_reference(dataset: Dataset, digest: str, language: str, provenance: Provenance, settings: Settings) -> Reference:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise InvalidReference("A valid original source hash is required.")
    snapshot = dataset.model_copy(deep=True)
    eligible = _validate(snapshot, digest, language, provenance)
    selected = eligible[:settings.max_cases]
    return Reference(snapshot, provenance, settings, frozenset(case.id for case in eligible),
                     frozenset(case.id for case in selected), split_holdout(selected, settings.holdout_seed))


def resolve_reference(source, digest, language, settings, capture_options, external, deadline, *, reserve_llm=False):
    from time import monotonic

    from app.characterization.models import Options, source_hash
    from app.characterization.service import characterize

    if source is not None:
        actual = source_hash(source)
        if digest is not None and actual != digest:
            raise StaleReference("Original source does not match the supplied hash.")
        digest = actual
    if not digest:
        raise InvalidReference("Supply original code or its SHA-256 hash.")
    if external is not None and settings.characterization_id:
        raise InvalidReference("Supply either a local dataset ID or an external dataset.")
    if external is not None:
        dataset, provenance = external, "external_dataset"
    elif settings.characterization_id:
        dataset, provenance = load_dataset(settings.characterization_id), "local_dataset"
    elif source is not None:
        capture_options = capture_options or Options()
        seconds = deadline - monotonic()
        if seconds < 1:
            raise InvalidReference("Sandbox budget expired before original capture.")
        bounds = {
            "max_total_cases": min(capture_options.max_total_cases, settings.max_cases),
            "max_duration_s": min(capture_options.max_duration_s, seconds),
        }
        if reserve_llm and settings.max_llm_calls < 3:
            bounds["llm_assisted"] = False
        dataset, provenance = characterize(source, language, capture_options.model_copy(update=bounds)), "captured"
    else:
        raise InvalidReference("Generating a characterization dataset requires the original code.")
    return prepare_reference(dataset, digest, language, provenance, settings)
