"""Generate bounded input data, prioritizing one-parameter branch boundaries."""

from collections import deque
from hashlib import sha256
import json
import math
import random

from app.characterization.models import Function, Input, Options

_GROUPS = {
    "number": (0, -3, 2.5, 1, -0.5, 10, 3),
    "string": ("", "text", "café", "0"),
    "collection": ([], [1], {}, {"x": 1}, ""),
    "mapping": ({}, {"x": 1}),
    "boolean": (False, True),
    "nullable": (None,),
    "coercion": ("1", False, "0", None, 0, []),
}
_GENERIC = (0, -1, 1.5, "", "text", [], [1], {}, {"x": 1}, False, True, None)


def input_key(arguments) -> str:
    return json.dumps(arguments, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def acceptable(arguments, max_bytes: int) -> bool:
    pending = [(value, 0) for value in arguments]
    while pending:
        value, depth = pending.pop()
        if depth > 8:
            return False
        if type(value) is int and abs(value) > 2**53 - 1:
            return False
        if type(value) is float and not math.isfinite(value):
            return False
        if isinstance(value, dict):
            pending.extend((item, depth + 1) for item in value.values())
        if isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
    try:
        return len(input_key(arguments).encode("utf-8")) <= max_bytes
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return False


def _base_value(parameter, position):
    if parameter.default:
        return parameter.default.value
    for hint, value in (
        ("number", 3 if position == 0 else 2), ("string", "text"), ("mapping", {"x": 1}),
        ("collection", [1]), ("boolean", True), ("nullable", None),
    ):
        if hint in parameter.hints:
            return value
    return 1


def _neighbors(value):
    if type(value) is int:
        return value - 1, value, value + 1
    return math.nextafter(value, -math.inf), value, math.nextafter(value, math.inf)


def _rows(function: Function, language: str, options: Options, suggestions):
    parameters = function.parameters
    baseline = [_base_value(parameter, index) for index, parameter in enumerate(parameters)]
    seen = set()
    rows = []

    def add(arguments, strategy):
        if len(rows) >= options.max_cases_per_function or not acceptable(arguments, options.max_input_bytes):
            return
        key = input_key(arguments)
        if key not in seen:
            seen.add(key)
            rows.append(Input(function=function.name, arguments=tuple(arguments), strategy=strategy))

    add(baseline, "baseline")
    for boundary in function.boundaries:
        index = next(i for i, p in enumerate(parameters) if p.name == boundary.parameter)
        for neighbor in _neighbors(boundary.threshold):
            arguments = baseline.copy()
            arguments[index] = neighbor
            add(arguments, "boundary")

    required = function.parameter_count if language == "python" else 0
    if language == "python":
        while required and parameters[required - 1].default is not None:
            required -= 1
    for size in range(function.parameter_count - 1, required - 1, -1):
        add(baseline[:size], "omitted")
        if language == "javascript":
            break
    for arguments in suggestions:
        if required <= len(arguments) <= function.parameter_count:
            add(arguments, "llm")

    seed = sha256(f"{options.seed}:{function.name}".encode()).digest()
    rng = random.Random(int.from_bytes(seed, "big"))
    pools = []
    for index, parameter in enumerate(parameters):
        primary = [value for hint in parameter.hints for value in _GROUPS[hint]]
        constants = [value for value in function.literals if type(value) in (int, float, str, bool)]
        alternatives = [*_GENERIC, *constants]
        rng.shuffle(alternatives)
        # Numeric hazards come early, then sample the broader invalid input space.
        pool = deque([*primary[:4], *alternatives, *primary[4:]])
        pools.append((index, pool))

    while pools and len(rows) < options.max_cases_per_function:
        for index, pool in pools:
            arguments = baseline.copy()
            arguments[index] = pool.popleft()
            add(arguments, "variation")
        pools = [(index, pool) for index, pool in pools if pool]
    return deque(rows)


def generate(functions: list[Function], language: str, options: Options,
             suggestions: dict | None = None) -> list[Input]:
    suggestions = suggestions or {}
    queues = [_rows(function, language, options, suggestions.get(function.name, ()))
              for function in functions if function.supported]
    cases = []
    while queues:
        for queue in queues:
            if queue:
                cases.append(queue.popleft())
                if len(cases) == options.max_total_cases:
                    return cases
        queues = [queue for queue in queues if queue]
    return cases
