"""Conservative discovery of top-level synchronous functions in original source."""

import ast
from collections import defaultdict
from dataclasses import dataclass
import json
import math
import re

from app.analyzer.engine import get_lang_and_parser
from app.characterization.models import Boundary, Function, LiteralValue, Parameter

_PY_MODULES = {"math", "random", "time"}
_PY_BUILTINS = {
    "None", "True", "False", "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float",
    "int", "len", "list", "long", "map", "max", "min", "pow", "range", "reduce", "repr", "reversed",
    "round", "set", "sorted", "str", "sum", "tuple", "type", "unicode", "xrange", "zip", "bytes",
    "Exception", "ArithmeticError", "AssertionError", "IndexError", "KeyError", "LookupError",
    "RuntimeError", "TypeError", "ValueError", "ZeroDivisionError", "object", "isinstance", "print",
}
_JS_BUILTINS = {
    "Math", "Date", "Number", "String", "Boolean", "Object", "Array", "JSON", "isNaN", "isFinite",
    "parseInt", "parseFloat", "undefined", "NaN", "Infinity", "console", "Error", "TypeError",
    "RangeError", "ReferenceError", "SyntaxError", "arguments",
}
_FUNCTION_NODES = {"function_definition", "function_declaration", "function_expression",
                   "arrow_function", "generator_function", "generator_function_declaration", "lambda"}
_TOP_LEVEL_DECLARATIONS = {"function_definition", "function_declaration", "generator_function_declaration"}
_LITERAL_NODES = {"integer", "float", "number", "string", "true", "false", "null", "none", "list",
                  "tuple", "dictionary", "array", "object", "unary_operator", "unary_expression"}
_COMPARISONS = {"<", "<=", ">", ">=", "==", "===", "!=", "!=="}
_BROWSER = {"$", "jQuery", "window", "document", "navigator", "HTMLElement", "localStorage",
            "sessionStorage", "XMLHttpRequest", "fetch"}
_MAX_EVIDENCE = 16


def _walk(node, *, cross_functions=True):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if cross_functions or current.type not in _FUNCTION_NODES:
            stack.extend(reversed(current.named_children))


def _text(node) -> str:
    return node.text.decode("utf-8")


def _literal(node, language: str) -> LiteralValue | None:
    if node is None or node.type not in _LITERAL_NODES or node.end_byte - node.start_byte > 256:
        return None
    # The two languages' string escape grammars differ. Plain JS strings and JSON
    # literals can be recognized; ambiguous escape forms are left unresolved.
    raw = _text(node)
    if language == "javascript":
        if re.fullmatch(r"'[^'\\\r\n]*'", raw):
            return LiteralValue(value=raw[1:-1])
        if re.fullmatch(r"[+-]?0[xX][0-9a-fA-F]+", raw):
            return LiteralValue(value=int(raw, 16))
    try:
        value = ast.literal_eval(raw) if language == "python" else json.loads(raw)
        if type(value) not in (int, float, str, bool, list, dict, type(None)):
            return None
        serialized = json.dumps(value, allow_nan=False, ensure_ascii=False)
        serialized.encode("utf-8")
        return LiteralValue(value=json.loads(serialized))
    except (ValueError, TypeError, SyntaxError, OverflowError, RecursionError):
        return None


def _identifiers(node) -> set[str]:
    if node is None:
        return set()
    if node.type == "identifier":
        return {_text(node)}
    if node.type in {"pattern_list", "tuple_pattern", "list_pattern", "as_pattern_target"}:
        return set().union(*(_identifiers(child) for child in node.named_children))
    return set()


def _params(node, language: str) -> tuple[tuple[Parameter, ...], bool]:
    params = node.child_by_field_name("parameters")
    if params is None:
        param = node.child_by_field_name("parameter")
        return ((Parameter(name=_text(param)),), True) if param and param.type == "identifier" else ((), False)
    result = []
    simple = True
    for child in params.named_children:
        if child.type == "comment":
            continue
        if child.type == "identifier":
            result.append(Parameter(name=_text(child)))
            continue
        name = child.child_by_field_name("name") or child.child_by_field_name("left")
        value = child.child_by_field_name("value") or child.child_by_field_name("right")
        if child.type in {"default_parameter", "assignment_pattern"} and name and name.type == "identifier":
            literal = _literal(value, language)
            result.append(Parameter(name=_text(name), default=literal))
            simple &= literal is not None and type(literal.value) not in (list, dict)
        else:
            simple = False
            result.append(Parameter(name=_text(name or child)[:80]))
    return tuple(result), simple


def _module_name(node) -> str | None:
    if node.type == "import_statement":
        names = node.children_by_field_name("name")
        if len(names) == 1 and _text(names[0]) in _PY_MODULES:
            return _text(names[0])
    return None


def _scope(node, language: str, allowed: set[str], dependencies: set[str],
           unsafe: set[str], risks: set[str], depth: int = 0) -> None:
    if depth >= 12:
        unsafe.add("Nested function depth exceeds the discovery limit.")
        return
    body = node.child_by_field_name("body")
    if body is None:
        unsafe.add("Function body could not be resolved.")
        return
    params, simple = _params(node, language)
    if node.type in {"generator_function", "generator_function_declaration"} or any(
        child.type in {"async", "*"} for child in node.children
    ):
        unsafe.add("Async functions and generators are unsupported.")
    name = node.child_by_field_name("name")
    locals_ = {parameter.name for parameter in params} | _identifiers(name)
    if not simple:
        unsafe.add("Dynamic defaults or variable/destructured parameters are unsupported.")

    nodes = list(_walk(body, cross_functions=False))
    for child in nodes:
        kind = child.type
        if kind in _FUNCTION_NODES:
            if kind in {"function_definition", "function_declaration"}:
                locals_.update(_identifiers(child.child_by_field_name("name")))
            continue
        if kind in {"assignment", "augmented_assignment", "variable_declarator", "for_statement", "for_in_statement",
                    "for_in_clause", "catch_clause", "as_pattern_target"}:
            target = (child.child_by_field_name("left") or child.child_by_field_name("name")
                      or child.child_by_field_name("parameter"))
            locals_.update(_identifiers(target if kind != "as_pattern_target" else child))
        if kind in {"import_statement", "import_from_statement"}:
            module = _module_name(child) if language == "python" else None
            if module:
                locals_.add(module)
                dependencies.add(module)
            else:
                unsafe.add("Unapproved import inside the function.")
                dependencies.add(_text(child)[:160])

    allowed = allowed | locals_
    for child in nodes:
        kind = child.type
        if kind in _FUNCTION_NODES:
            _scope(child, language, allowed, dependencies, unsafe, risks, depth + 1)
            continue
        if kind in {"global_statement", "nonlocal_statement", "with_statement", "await", "yield",
                    "yield_expression", "exec_statement", "class_definition", "class_declaration",
                    "generator_function", "generator_function_declaration", "this", "super"}:
            unsafe.add(f"Unsupported stateful or dynamic construct: {kind}.")
        if kind in {"import_statement", "import_from_statement"}:
            continue
        if kind not in {"identifier", "shorthand_property_identifier"}:
            continue
        text = _text(child)
        parent = child.parent
        if parent.type in {"dotted_name", "aliased_import", "import_from_statement", "import_statement"}:
            continue
        if parent.type in {"attribute", "keyword_argument"} and any(
            parent.child_by_field_name(field) == child for field in ("attribute", "name")
        ):
            continue
        if text in {"random", "time", "Date"} and text in allowed:
            risks.add(text)
        if text == "Math" and parent.type == "member_expression":
            prop = parent.child_by_field_name("property")
            if prop and _text(prop) == "random":
                risks.add("Math.random")
        if text not in allowed:
            dependencies.add(text)
            label = "Browser dependency" if text in _BROWSER else "Unresolved reference"
            unsafe.add(f"{label}: {text[:80]}.")


def _kind(value):
    return {
        bool: "boolean", int: "number", float: "number", str: "string",
        list: "collection", dict: "mapping", type(None): "nullable",
    }.get(type(value))


def _evidence(body, parameters, language):
    names = {p.name for p in parameters}
    hints = defaultdict(set)
    for param in parameters:
        if param.default:
            hints[param.name].add(_kind(param.default.value))
    conditions, boundaries, constants = [], [], {}
    if body is None:
        return hints, conditions, boundaries, constants
    for node in _walk(body, cross_functions=False):
        children = [c for c in node.children if c.type != "comment"]
        condition = node.child_by_field_name("condition")
        if condition and len(conditions) < _MAX_EVIDENCE:
            conditions.append(_text(condition)[:160])
        if node.type in {"comparison_operator", "binary_expression"}:
            for left, op, right in zip(children[::2], children[1::2], children[2::2]):
                operator = _text(op)
                if language == "javascript" and operator in {"==", "!="}:
                    for name in names & (_identifiers(left) | _identifiers(right)):
                        hints[name].add("coercion")
                for index, (candidate, value) in enumerate(((left, right), (right, left))):
                    if candidate.type != "identifier" or _text(candidate) not in names:
                        continue
                    name = _text(candidate)
                    literal = _literal(value, language)
                    if literal:
                        hints[name].add(_kind(literal.value))
                        if (operator in _COMPARISONS and type(literal.value) in (int, float)
                                and abs(literal.value) <= 2**53 - 2 and len(boundaries) < _MAX_EVIDENCE):
                            oriented = operator.translate(str.maketrans("<>", "><")) if index else operator
                            boundaries.append(Boundary(parameter=name, operator=oriented, threshold=literal.value))
                    elif operator in {"/", "//", "-", "*", "%", "**"}:
                        hints[name].add("number")
        if node.type == "binary_operator":
            op = node.child_by_field_name("operator")
            if op and _text(op) in {"/", "//", "-", "*", "%", "**"}:
                hints_for = names & set().union(*(_identifiers(child) for child in node.named_children))
                for name in hints_for:
                    hints[name].add("number")
        if node.type in {"subscript", "subscript_expression", "member_expression"}:
            target = node.child_by_field_name("value") or node.child_by_field_name("object")
            subscript = node.child_by_field_name("subscript")
            literal = _literal(subscript, language)
            for name in names & _identifiers(target):
                hints[name].add("mapping" if literal and isinstance(literal.value, str) else "collection")
        if language == "python" and node.type == "call":
            callee, arguments = node.child_by_field_name("function"), node.child_by_field_name("arguments")
            if callee and _text(callee) == "len" and arguments:
                for name in names & set().union(*(_identifiers(arg) for arg in arguments.named_children)):
                    hints[name].add("collection")
        if len(constants) < _MAX_EVIDENCE:
            literal = _literal(node, language)
            if literal:
                constants.setdefault(json.dumps(literal.value, sort_keys=True), literal.value)
    return hints, conditions, boundaries, constants


def discover(source: str, language: str, maximum: int, *, repository_bindings=(), repository_nodes=(), repository=False, repository_exports=None) -> tuple[list[Function], list[str], bool]:
    _, parser = get_lang_and_parser(language)
    tree = parser.parse(source.encode("utf-8"))
    if tree.root_node.has_error:
        return [], ["Tree-sitter found a syntax error in the original source."], False

    entries, issues, module_names, required_imports = [], [], set(), set()

    def add_entry(node, name=None):
        binding = name or node.child_by_field_name("name")
        if binding:
            entries.append((_text(binding), node))
    for node in tree.root_node.named_children:
        if repository_exports and node.start_byte in repository_exports:
            value = node.named_children[0].child_by_field_name("right")
            entries.append((repository_exports[node.start_byte], value))
            continue
        if node.start_byte in repository_nodes:
            continue
        if repository and language == "javascript" and node.type == "export_statement":
            declaration = node.child_by_field_name("declaration")
            if declaration is None:
                continue
            node = declaration
        if node.type in {"comment", "hash_bang_line"}:
            continue
        if node.type == "expression_statement" and (
            len(node.named_children) == 1 and node.named_children[0].type == "string"
        ):
            continue
        if language == "python" and node.type == "future_import_statement":
            required_imports.add("__future__")
            continue
        if node.type in {"import_statement", "import_from_statement"}:
            module = _module_name(node) if language == "python" else None
            if module:
                module_names.add(module)
                required_imports.add(module)
            else:
                dependency = _text(node)[:160]
                required_imports.add(dependency)
                issues.append(f"Unsupported top-level import at line {node.start_point[0] + 1}: {dependency}.")
            continue
        if node.type == "decorated_definition":
            function = node.child_by_field_name("definition")
            if function and function.type == "function_definition":
                add_entry(function)
            issues.append("Decorated definitions can execute code during module loading.")
        elif node.type in _TOP_LEVEL_DECLARATIONS:
            add_entry(node)
        elif language == "javascript" and node.type == "variable_declaration" and all(
            child.type == "variable_declarator"
            and child.child_by_field_name("value") is not None
            and child.child_by_field_name("value").type == "function_expression"
            and child.child_by_field_name("name").type == "identifier"
            for child in node.named_children if child.type != "comment"
        ):
            for child in node.named_children:
                if child.type != "comment":
                    add_entry(child.child_by_field_name("value"), child.child_by_field_name("name"))
        else:
            issues.append(f"Unsupported top-level {node.type} at line {node.start_point[0] + 1}.")

    # Never load a module whose function defaults execute arbitrary top-level logic.
    if language == "python":
        for _, node in entries:
            parameters = node.child_by_field_name("parameters")
            if any(child.type.startswith("typed") or (
                child.type == "default_parameter" and (
                    (value := _literal(child.child_by_field_name("value"), language)) is None
                    or isinstance(value.value, (dict, list))
                )
            ) for child in parameters.named_children) or node.child_by_field_name("return_type"):
                issues.append("Module has dynamic, mutable or unsupported Python defaults or annotations.")
                break

    occurrences = defaultdict(int)
    for name, _ in entries:
        occurrences[name] += 1

    functions = []
    for name, node in entries[:maximum]:
        params, _ = _params(node, language)
        dependencies, unsafe, risks = set(required_imports), set(), set()
        if issues:
            unsafe.add("The original module has unsupported top-level constructs.")
        if occurrences[name] > 1:
            unsafe.add("Duplicate function name makes the original binding ambiguous.")
        builtins = _PY_BUILTINS if language == "python" else _JS_BUILTINS
        _scope(node, language, builtins | module_names | {name} | set(repository_bindings), dependencies, unsafe, risks)
        hints, conditions, boundaries, constants = _evidence(node.child_by_field_name("body"), params, language)
        functions.append(Function(
            name=name, parameters=tuple(p.model_copy(update={"hints": tuple(sorted(hints[p.name] - {None}))})
                                       for p in params),
            parameter_count=len(params), start_line=node.start_point[0] + 1, end_line=node.end_point[0] + 1,
            conditions=tuple(conditions), boundaries=tuple(boundaries), literals=tuple(constants.values()),
            dependencies=tuple(sorted(dependencies)[:_MAX_EVIDENCE]),
            external_state=tuple(sorted(risks | {
                item for item in unsafe if item.startswith((
                    "Browser dependency", "Unresolved reference", "Unapproved import",
                    "Unsupported stateful", "The original module",
                ))
            })[:_MAX_EVIDENCE]),
            nondeterminism_risks=tuple(sorted(risks)), supported=not unsafe,
            unsupported_reasons=tuple(sorted(unsafe)[:_MAX_EVIDENCE]),
        ))
    return functions, list(dict.fromkeys(issues))[:_MAX_EVIDENCE], len(entries) > maximum
