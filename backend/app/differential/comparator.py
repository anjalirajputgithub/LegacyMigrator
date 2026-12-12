"""Compare validated wire observations without executing or interpreting their content."""

import base64
from decimal import Decimal, InvalidOperation, localcontext
import json

from app.characterization.models import Observation
from app.differential.models import Difference, Policy

_NUMERIC = {"int", "float", "number"}
_ORDERED = {"array", "list", "tuple"}
_MAPPING = {"dict", "object"}


def _wire(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _numeric_equal(left, right, policy):
    try:
        a, b = Decimal(left["value"]), Decimal(right["value"])
        if a.is_nan() or b.is_nan():
            return a.is_nan() and b.is_nan()
        if a.is_infinite() or b.is_infinite():
            return a == b
        if a == b:
            return not (a.is_zero() and b.is_zero()) or a.is_signed() == b.is_signed()
        if left["type"] == right["type"] == "int":
            return False
        with localcontext() as context:
            context.prec = 2048
            tolerance = max(Decimal(str(policy.abs_tolerance)),
                            max(abs(a), abs(b)) * Decimal(str(policy.rel_tolerance)))
            return abs(a - b) <= tolerance
    except InvalidOperation:
        return False


def _compare_value(left, right, policy, path):
    before, after = left["type"], right["type"]
    a, b = left["value"], right["value"]
    if before in _NUMERIC and after in _NUMERIC:
        equal = _numeric_equal(left, right, policy)
        if before != after and policy.strict_types:
            kind = "return_type_mismatch" if equal else "return_value_and_type_mismatch"
            return Difference(category=kind, path=path, detail=f"Numeric tags differ ({before} → {after}).")
        if equal:
            return None
        return Difference(category="return_value_mismatch", path=path, detail="Numeric values differ.")
    if before != after:
        return Difference(category="return_type_mismatch", path=path, detail=f"Value tags differ ({before} → {after}).")
    if before in _ORDERED:
        if len(a) != len(b):
            return Difference(category="return_value_mismatch", path=path, detail="Sequence lengths differ.")
        for position, (expected, actual) in enumerate(zip(a, b)):
            difference = _compare_value(expected, actual, policy, f"{path}[{position}]")
            if difference:
                return difference
        return None
    if before in _MAPPING:
        expected = {_wire(key): value for key, value in a}
        actual = {_wire(key): value for key, value in b}
        if expected.keys() != actual.keys():
            return Difference(category="return_value_mismatch", path=path, detail="Mapping keys differ.")
        for position, key in enumerate(sorted(expected)):
            # Use positions so arbitrary user-supplied keys never become prompt instructions.
            difference = _compare_value(expected[key], actual[key], policy, f"{path}.entry[{position}]")
            if difference:
                return difference
        return None
    if before in {"set", "frozenset"}:
        equal = sorted(map(_wire, a)) == sorted(map(_wire, b))
    elif before == "bytes":
        equal = base64.b64decode(a) == base64.b64decode(b)
    else:
        equal = a == b
    if equal:
        return None
    return Difference(category="return_value_mismatch", path=path, detail="Observed values differ.")


def _stdout(observation):
    return base64.b64decode(observation.stdout) if observation.stdout_encoding == "base64" else observation.stdout.encode()


def compare(expected: Observation, actual: Observation, policy: Policy) -> Difference | None:
    if expected.kind != actual.kind:
        return Difference(category="exception_outcome_mismatch", path="$", detail="A return and an exception differ.")
    if expected.kind == "raised":
        if expected.exception.category != actual.exception.category:
            return Difference(category="exception_category_mismatch", path="$", detail="Exception categories differ.")
        if policy.compare_exception_messages and expected.exception.message != actual.exception.message:
            return Difference(category="exception_message_mismatch", path="$", detail="Exception messages differ.")
    else:
        difference = _compare_value(expected.result.model_dump(), actual.result.model_dump(), policy, "$")
        if difference:
            return difference
    if policy.compare_stdout and _stdout(expected) != _stdout(actual):
        return Difference(category="stdout_mismatch", path="$stdout", detail="Captured standard output differs.")
    return None
