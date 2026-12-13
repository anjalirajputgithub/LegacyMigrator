from app.characterization.models import Observation, TaggedValue
from app.differential.comparator import compare
from app.differential.models import Policy


def returned(kind, value, stdout=""):
    return Observation(kind="returned", result=TaggedValue(type=kind, value=value), stdout=stdout)


def test_strict_types_distinguish_python_division_and_booleans():
    assert compare(returned("int", "2"), returned("float", "2.5"), Policy()).category == "return_value_and_type_mismatch"
    assert compare(returned("bool", True), returned("int", "1"), Policy()).category == "return_type_mismatch"


def test_tolerance_is_explicit_and_applies_recursively():
    one = returned("list", [{"type": "float", "value": "1.0001"}])
    two = returned("list", [{"type": "float", "value": "1.0002"}])
    assert compare(one, two, Policy()).path == "$[0]"
    assert compare(one, two, Policy(abs_tolerance=0.001)) is None


def test_undefined_and_null_are_not_equivalent():
    assert compare(returned("undefined", None), returned("null", None), Policy()).category == "return_type_mismatch"


def reference_data(source="function f(x){return x;}", language="javascript", rows=None):
    from app.characterization.input_generator import input_key
    from app.characterization.models import Case, Dataset, Function, Options, Parameter, RuntimeInfo, case_identifier, source_hash

    runtime = "node" if language == "javascript" else "python2.7"
    digest = source_hash(source)
    options = Options()
    if rows is None:
        rows = [(i, "captured", returned("number", str(i))) for i in range(8)]
    return Dataset(
        status="completed" if all(status == "captured" for _, status, _ in rows) else "partial",
        language=language, runtime=RuntimeInfo(id=runtime, image="approved:1", enabled=True),
        source_sha256=digest, options=options, unsupported_functions=(), discovery_truncated=False,
        functions=(Function(name="f", parameters=(Parameter(name="x"),), parameter_count=1,
                            start_line=1, end_line=1, supported=True),),
        supported_functions=1, generated_cases=len(rows),
        captured_cases=sum(status == "captured" for _, status, _ in rows),
        nondeterministic_cases=sum(status == "nondeterministic" for _, status, _ in rows),
        execution_errors=0, llm_input_requests=0, duration_s=1, issues=(),
        cases=tuple(Case(
            id=case_identifier(digest, runtime, options.seed, "f", input_key((value,))),
            function="f", arguments=(value,), strategy="variation", seed=options.seed, source_sha256=digest,
            runtime=runtime, status=status, expected=expected, executions=2, exit_code=0,
        ) for value, status, expected in rows),
    )


def test_reference_rejects_stale_or_duplicate_cases():
    import pytest
    from app.differential.models import Settings
    from app.differential.reference import InvalidReference, StaleReference, prepare_reference

    data = reference_data()
    with pytest.raises(StaleReference):
        prepare_reference(data, "f" * 64, "javascript", "captured", Settings())
    duplicate = data.model_copy(update={"cases": (data.cases[0],) * len(data.cases)})
    with pytest.raises(InvalidReference, match="duplicate"):
        prepare_reference(duplicate, data.source_sha256, "javascript", "captured", Settings())


def test_holdout_detects_hardcoding_and_never_enters_feedback():
    from unittest.mock import Mock
    from app.characterization.executor import Capture
    from app.differential.counterexamples import select
    from app.differential.models import Settings
    from app.differential.reference import prepare_reference
    from app.differential.service import verify_candidate

    data = reference_data()
    settings = Settings()
    reference = prepare_reference(data, data.source_sha256, "javascript", "captured", settings)
    visible = {case.arguments for case in data.cases if case.id not in reference.holdout_ids}
    executor = Mock()
    executor.run.side_effect = lambda _runtime, _code, row, _timeout: Capture(
        "observed", returned("number", str(row.arguments[0] if row.arguments in visible else -1)), 0,
    )
    report = verify_candidate(reference, "function f(x){return 0;}", executor=executor)
    assert report.status == "regression_detected" and report.holdout.status == "failed"
    assert report.matched_cases > 0 and report.mismatched_cases > 0
    assert report.counterexamples and not select(report.cases, settings, for_repair=True)


def test_zero_observations_and_infrastructure_failures_are_never_equivalent():
    from unittest.mock import Mock
    from app.characterization.executor import Capture
    from app.differential.models import Settings
    from app.differential.reference import prepare_reference
    from app.differential.service import verify_candidate

    executor = Mock()
    executor.run.return_value = Capture("infrastructure_error", detail="Required image missing.")
    empty = reference_data(rows=[(0, "nondeterministic", None)])
    reference = prepare_reference(empty, empty.source_sha256, "javascript", "captured", Settings())
    result = verify_candidate(reference, "candidate", executor=executor)
    assert result.status == "unsupported" and result.match_rate is None and result.nondeterministic_cases == 1
    executor.run.assert_not_called()
    data = reference_data()
    reference = prepare_reference(data, data.source_sha256, "javascript", "captured", Settings())
    result = verify_candidate(reference, "candidate", executor=executor)
    assert result.status == "error" and result.infrastructure_errors == 1 and result.mismatched_cases == 0
    assert result.executed_cases == 0


def test_exceptions_and_output_policy():
    from app.characterization.models import Raised

    def raised(category, message, stdout=""):
        return Observation(kind="raised", exception=Raised(category=category, message=message), stdout=stdout)

    left = raised("KeyError", "'x'", "a")
    assert compare(left, raised("TypeError", "'x'", "a"), Policy()).category == "exception_category_mismatch"
    assert compare(left, raised("KeyError", "changed", "a"), Policy()).category == "exception_message_mismatch"
    policy = Policy(compare_exception_messages=False, compare_stdout=False)
    assert compare(left, raised("KeyError", "changed", "b"), policy) is None
    assert compare(left, raised("KeyError", "'x'", "b"), Policy()).category == "stdout_mismatch"
    assert compare(returned("float", "nan"), returned("float", "NaN"), Policy()) is None
    assert compare(returned("float", "-0.0"), returned("float", "0.0"), Policy()).category == "return_value_mismatch"


def test_deduplicates_and_caps_feedback_and_excludes_unstable_observations():
    from unittest.mock import Mock
    from app.characterization.executor import Capture
    from app.differential.counterexamples import select
    from app.differential.models import Settings
    from app.differential.reference import prepare_reference
    from app.differential.service import verify_candidate

    data = reference_data(rows=[(0, "captured", returned("number", "0")),
                                (1, "captured", returned("number", "1")),
                                (2, "nondeterministic", None)])
    reference = prepare_reference(data, data.source_sha256, "javascript", "captured", Settings())
    executor = Mock()
    executor.run.return_value = Capture("observed", returned("number", "99"), 0)
    report = verify_candidate(reference, "candidate", executor=executor)
    assert report.mismatched_cases == 2 and len(report.counterexamples) == 1
    assert report.nondeterministic_cases == 1 and executor.run.call_count == 4
    assert not select(report.cases, Settings(max_feedback_bytes=256), for_repair=True)


def test_candidate_nondeterminism_and_process_exit_are_distinct():
    from unittest.mock import Mock
    from app.characterization.executor import Capture
    from app.differential.models import Settings
    from app.differential.reference import prepare_reference
    from app.differential.service import verify_candidate

    data = reference_data(rows=[(0, "captured", returned("number", "0"))])
    reference = prepare_reference(data, data.source_sha256, "javascript", "captured", Settings())
    executor = Mock()
    executor.run.side_effect = [Capture("observed", returned("number", "0"), 0),
                                Capture("observed", returned("number", "1"), 0)]
    assert verify_candidate(reference, "candidate", executor=executor).nondeterministic_cases == 1
    executor.run.side_effect = None
    executor.run.return_value = Capture("exited", exit_code=5)
    report = verify_candidate(reference, "candidate", executor=executor)
    assert report.counterexamples[0].difference.category == "exit_behavior_mismatch"
    assert report.counterexamples[0].candidate_exit_code == 5


def test_demo_inputs_reach_division_by_zero_and_type_coercion():
    from app.characterization.discovery import discover
    from app.characterization.input_generator import generate
    from app.characterization.models import Options
    from tests.test_differential_docker import DEMO

    for language, required in (("python", (3, 0)), ("javascript", ("1",))):
        functions, _, _ = discover(DEMO[language][0], language, 2)
        options = Options(max_cases_per_function=3, max_total_cases=3)
        cases = generate(functions, language, options)
        assert required in {case.arguments for case in cases}


def test_limits_leave_missing_eligible_cases_partial():
    from unittest.mock import Mock
    from app.characterization.executor import Capture
    from app.differential.models import Settings
    from app.differential.reference import prepare_reference
    from app.differential.service import verify_candidate

    data = reference_data()
    reference = prepare_reference(data, data.source_sha256, "javascript", "captured", Settings(max_cases=1))
    executor = Mock()
    executor.run.return_value = Capture("observed", returned("number", "0"), 0)
    report = verify_candidate(reference, "candidate", executor=executor)
    assert report.status == "partial" and report.skipped_cases == 7
    assert report.match_rate == 1 and report.verified_case_fraction == 1 / 8
