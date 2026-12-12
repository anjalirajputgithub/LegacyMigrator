from app.characterization.discovery import discover
from app.characterization.input_generator import generate
from app.characterization.models import Options


def test_discovers_python_parameters_defaults_and_boundaries():
    functions, issues, truncated = discover(
        "def discount(total, minimum=100):\n    if total >= 50:\n        return total / minimum\n",
        "python", 10,
    )
    assert not issues and not truncated
    function = functions[0]
    assert function.name == "discount"
    assert function.parameter_count == 2
    assert (function.start_line, function.end_line) == (1, 3)
    assert function.parameters[1].default.value == 100
    assert any(b.parameter == "total" and b.threshold == 50 for b in function.boundaries)


def test_discovery_marks_external_and_browser_dependencies():
    functions, _, _ = discover(
        "function render(x){return $(x).text();}\nfunction internal(x){ function add(y){return x+y;} return add(2); }",
        "javascript", 5,
    )
    assert functions[0].supported is False
    assert functions[0].external_state
    assert functions[1].supported is True


def test_generation_covers_threshold_without_cartesian_product():
    functions, _, _ = discover(
        "def decide(x):\n    if x >= 100:\n        return 1\n    return 0\n", "python", 5,
    )
    opts = Options(max_total_cases=8, max_cases_per_function=6, seed=42)
    first = generate(functions, "python", opts)
    assert first == generate(functions, "python", opts)
    assert {99, 100, 101}.issubset({case.arguments[0] for case in first})
    assert len(first) <= 6


def test_rows_are_allocated_fairly_under_global_budget():
    functions, _, _ = discover("function a(x){return x;} function b(x){return x;}", "javascript", 5)
    cases = generate(functions, "javascript", Options(max_total_cases=2, max_cases_per_function=5))
    assert [case.function for case in cases] == ["a", "b"]


def test_only_consistent_runtime_results_become_expected(monkeypatch, tmp_path):
    from unittest.mock import Mock

    from app.characterization.executor import Capture
    from app.characterization.models import Observation, TaggedValue
    from app.characterization.service import characterize

    first = Observation(kind="returned", result=TaggedValue(type="number", value="1"), stdout="")
    second = Observation(kind="returned", result=TaggedValue(type="number", value="2"), stdout="")
    executor = Mock()
    executor.run.side_effect = [Capture("observed", first), Capture("observed", second)]
    monkeypatch.setenv("CHARACTERIZATION_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    data = characterize("function f(x){return x;}", "javascript", Options(max_total_cases=1), executor=executor)
    assert data.status == "partial"
    assert data.nondeterministic_cases == 1
    assert data.cases[0].expected is None
    assert (tmp_path / f"{data.dataset_id}.json").is_file()


def test_source_hash_rejects_a_changed_source(monkeypatch, tmp_path):
    import pytest

    from app.characterization.service import characterize

    monkeypatch.setenv("CHARACTERIZATION_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "metrics.sqlite"))
    data = characterize("function f(){return document.title;}", "javascript", Options())
    with pytest.raises(ValueError, match="stale"):
        data.validate_source("function f(){return 1;}")


def test_real_fixture_discovery_classifies_browser_and_observes_closures():
    from pathlib import Path

    fixtures = Path(__file__).with_name("samples")
    javascript = (fixtures / "characterization_es5.js").read_text(encoding="utf-8")
    functions, issues, truncated = discover(javascript, "javascript", 20)
    assert not issues and not truncated
    assert {function.name for function in functions if not function.supported} == {"renderText"}
    assert any(function.name == "signed" for function in functions)
    assert next(function for function in functions if function.name == "changing").nondeterminism_risks
    cases = generate(functions, "javascript", Options(max_total_cases=64))
    assert any(case.function == "same" and case.arguments == ("1", 1) for case in cases)

    python = (fixtures / "characterization_python2.py").read_text(encoding="utf-8")
    functions, issues, truncated = discover(python, "python", 20)
    assert not issues and not truncated
    assert all(function.supported for function in functions)
    cases = generate(functions, "python", Options(max_total_cases=64))
    divide = {case.arguments for case in cases if case.function == "divide"}
    assert {(3, 2), (-3, 2), (2.5, 2), (3, 0)} <= divide


def test_variadic_python_function_does_not_block_an_independent_function():
    functions, issues, _ = discover("def f(*args):\n return args\ndef g(x):\n return x\n", "python", 5)
    assert not issues
    assert [function.supported for function in functions] == [False, True]


def test_discovery_and_input_budgets_are_independent():
    functions, _, truncated = discover("function f(a,b) {return a+b;} function g(){return 0;}",
                                       "javascript", 1)
    assert len(functions) == 1 and truncated
    options = Options(max_input_bytes=16, max_total_cases=3, max_cases_per_function=3)
    assert len(generate(functions, "javascript", options, {"f": [("x" * 1000, 2)]})) <= 3
    assert all("x" * 1000 not in case.arguments for case in generate(
        functions, "javascript", options, {"f": [("x" * 1000, 2)]},
    ))


def test_future_division_directive_remains_in_original_source():
    functions, issues, _ = discover("from __future__ import division\ndef f(a,b):\n return a/b", "python", 2)
    assert not issues and functions[0].supported
    assert "__future__" in functions[0].dependencies
