"""Tree-sitter import and public-interface evidence for portable local modules."""

import json
from pathlib import PurePosixPath
import posixpath
import re
import sys

from app.analyzer.engine import get_lang_and_parser
from app.analyzer.validation import migration_findings
from app.repository.models import Edge, FileAnalysis

LANGUAGES = {".py": "python", ".js": "javascript", ".cjs": "javascript", ".mjs": "javascript"}
_MANIFESTS = {"package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
              "requirements.txt", "setup.py", "setup.cfg", "pyproject.toml", "pipfile", "pipfile.lock", "poetry.lock"}
_PY_STDLIB = sys.stdlib_module_names | {"__future__", "__builtin__", "ConfigParser", "urllib2", "urlparse",
    "SocketServer", "Queue", "StringIO", "cStringIO", "cPickle", "BaseHTTPServer", "SimpleHTTPServer", "Tkinter"}
_NODE_STDLIB = {"assert", "buffer", "child_process", "cluster", "crypto", "dgram", "dns", "events", "fs",
    "http", "https", "module", "net", "os", "path", "perf_hooks", "process", "querystring", "readline",
    "stream", "string_decoder", "test", "timers", "tls", "tty", "url", "util", "v8", "vm", "worker_threads", "zlib"}


def walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def text(node):
    return node.text.decode("utf-8") if node is not None else ""


def parse(source, language):
    _, parser = get_lang_and_parser(language)
    return parser.parse(source.encode("utf-8")).root_node


def kind_of(path):
    item = PurePosixPath(path)
    if item.name.lower() in _MANIFESTS or re.fullmatch(r"requirements[-_.].*\.txt", item.name.lower()):
        return "manifest"
    if item.suffix.lower() not in LANGUAGES:
        return "asset"
    if item.name == "__init__.py":
        return "package"
    if ("tests" in item.parts or "test" in item.parts or item.name.startswith("test_")
            or item.name.endswith(("_test.py", ".test.js", ".test.cjs", ".test.mjs", ".spec.js"))):
        return "test"
    return "source"


def _signature(node):
    parameters = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
    if parameters is not None:
        return "(" + ", ".join(text(child).strip() for child in parameters.named_children if child.type != "comment") + ")" if parameters.type != "identifier" else "(" + text(parameters) + ")"
    return "class" if "class" in node.type else "binding"


def _declarations(node):
    name = node.child_by_field_name("name")
    if name and node.type in {"function_definition", "class_definition", "function_declaration", "class_declaration"}:
        return {text(name): _signature(node)}
    if node.type in {"variable_declaration", "lexical_declaration"}:
        return {text(binding.child_by_field_name("name")): _signature(binding.child_by_field_name("value"))
                if binding.child_by_field_name("value") and binding.child_by_field_name("value").type in
                {"function_expression", "arrow_function", "class"} else "binding"
                for binding in node.named_children if binding.type == "variable_declarator"
                and binding.child_by_field_name("name") and binding.child_by_field_name("name").type == "identifier"}
    if node.type == "decorated_definition":
        child = node.child_by_field_name("definition")
        return _declarations(child) if child else {}
    return {}


def interfaces(root, language):
    local = {}
    for node in root.named_children:
        local.update(_declarations(node.child_by_field_name("declaration") or node))
    if language == "python":
        return {key: value for key, value in local.items() if not key.startswith("_")}, None
    exports, formats = {}, set()
    for node in root.named_children:
        if node.type == "export_statement":
            formats.add("esm")
            declaration = node.child_by_field_name("declaration")
            if any(c.type == "default" for c in node.children):
                exports["default"] = _signature(declaration) if declaration else "binding"
            elif declaration:
                exports.update(_declarations(declaration))
            for clause in walk(node):
                if clause.type == "export_specifier":
                    name = text(clause.child_by_field_name("name"))
                    alias = text(clause.child_by_field_name("alias"))
                    exports[alias or name] = local.get(name, "binding")
                if clause.type == "namespace_export" or any(child.type == "*" for child in clause.children):
                    exports["*"] = "re-export"
        elif node.type == "expression_statement" and node.named_children:
            expression = node.named_children[0]
            if expression.type != "assignment_expression":
                continue
            left = re.sub(r"\s+", "", text(expression.child_by_field_name("left")))
            right = expression.child_by_field_name("right")
            if left == "module.exports" and right is not None:
                formats.add("commonjs")
                if right.type == "object":
                    for child in right.named_children:
                        if child.type == "shorthand_property_identifier":
                            exports[text(child)] = local.get(text(child), "binding")
                        elif child.type == "pair":
                            name = text(child.child_by_field_name("key")).strip("'\"")
                            value = child.child_by_field_name("value")
                            exports[name] = local.get(text(value), _signature(value) if value else "binding")
                else:
                    exports["default"] = local.get(text(right), _signature(right))
            elif match := re.fullmatch(r"(?:module\.exports|exports)\.([$\w]+)", left):
                formats.add("commonjs")
                exports[match.group(1)] = local.get(text(right), _signature(right) if right else "binding")
    module_format = "mixed" if len(formats) > 1 else next(iter(formats), "script")
    return dict(sorted((exports if formats else local).items())), module_format


def _literal(node):
    raw = text(node)
    if node is not None and node.type == "string" and re.fullmatch(r"""['"][^'"\\\r\n]*['"]""", raw):
        return raw[1:-1]
    return None


def manifest_packages(files):
    names = set()
    for path, payload in files.items():
        name = PurePosixPath(path).name
        if name == "package.json":
            try:
                data = json.loads(payload)
                for field in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                    if isinstance(data, dict) and isinstance(data.get(field), dict):
                        names.update(data[field])
            except (ValueError, RecursionError):
                continue
        elif name.startswith("requirements") and name.endswith(".txt"):
            for line in payload.decode("utf-8").splitlines():
                match = re.match(r"^\s*([A-Za-z0-9_.-]+)", line)
                if match:
                    names.add(match.group(1).replace("-", "_").lower())
    return names


def _py_targets(module, source, files):
    package = posixpath.dirname(source)
    dots = len(module) - len(module.lstrip("."))
    name = module[dots:].replace(".", "/")
    if dots:
        anchor = package.split("/") if package else []
        if len(anchor) < dots:
            return []
        root = "/".join(anchor[:len(anchor) - dots + 1])
        bases = [posixpath.join(root, name).rstrip("/")]
    else:
        bases = [posixpath.join(root, name) for root in dict.fromkeys(("", "src", package))]
    return sorted({target for base in bases for target in (base + ".py", posixpath.join(base, "__init__.py"))
                   if target in files})


def _js_target(ref, source, files, kind):
    base = posixpath.normpath(posixpath.join(posixpath.dirname(source), ref))
    if base == ".." or base.startswith("../"):
        return None
    candidates = [base]
    if kind == "require" and not PurePosixPath(base).suffix:
        candidates.extend((base + ".js", f"{base}/index.js"))
        manifest = files.get(f"{base}/package.json")
        if manifest:
            try:
                main = json.loads(manifest).get("main")
                if isinstance(main, str):
                    entry = posixpath.normpath(posixpath.join(base, main))
                    if entry.startswith(base + "/"):
                        candidates[2:2] = [entry, entry + ".js", f"{entry}/index.js"]
            except (ValueError, AttributeError, RecursionError):
                pass
    return next((path for path in candidates if path in files and PurePosixPath(path).suffix in LANGUAGES
                 and LANGUAGES[PurePosixPath(path).suffix] == "javascript"), None)


def _edge(path, node, ref, kind, language, files, packages, symbols=(), bindings=()):
    data = dict(source=path, reference=ref or "(computed)", import_type=kind, symbols=symbols,
                bindings=bindings, line=node.start_point[0] + 1)
    if not ref:
        return Edge(**data, status="dynamic", reason="The module name is not a supported static literal.")
    if language == "python":
        matches = _py_targets(ref, path, files)
        if len(matches) == 1:
            return Edge(**data, target=matches[0], status="local")
        if len(matches) > 1:
            return Edge(**data, status="unresolved", reason="Multiple local Python module roots match.")
        root = ref.split(".")[0]
        if root in _PY_STDLIB:
            return Edge(**data, status="stdlib")
        if root.lower() in packages:
            return Edge(**data, status="external", reason="Declared third-party dependency.")
    else:
        if ref.startswith(("./", "../")):
            if target := _js_target(ref, path, files, kind):
                return Edge(**data, target=target, status="local")
        elif ref.removeprefix("node:").split("/")[0] in _NODE_STDLIB:
            return Edge(**data, status="stdlib")
        elif re.match(r"^[@\w]", ref):
            return Edge(**data, status="external", reason="Bare Node package specifier.")
    return Edge(**data, status="unresolved", reason="No supported local module resolution was found.")


def _alias(node):
    if node.type in {"aliased_import", "import_specifier", "export_specifier"}:
        name = text(node.child_by_field_name("name"))
        return name, text(node.child_by_field_name("alias")) or name
    return text(node), text(node)


def _require_bindings(node):
    parent = node.parent
    if parent and parent.type == "variable_declarator":
        name = parent.child_by_field_name("name")
        if name and name.type == "identifier":
            return (), (text(name),)
        if name and name.type == "object_pattern":
            pairs = [(text(c.child_by_field_name("key")), text(c.child_by_field_name("value")))
                     if c.type == "pair_pattern" else (text(c), text(c)) for c in name.named_children]
            return tuple(a for a, _ in pairs), tuple(b for _, b in pairs)
    return (), ()


def dependencies(path, root, language, files, packages):
    if language == "python":
        parent = PurePosixPath(path).parent
        for folder in (parent, *parent.parents):
            target = str(folder / "__init__.py")
            if folder != PurePosixPath(".") and target in files and target != path:
                yield Edge(source=path, reference=folder.name, target=target, status="local",
                           import_type="package_initializer", line=0)
    for node in walk(root):
        if language == "python" and node.type == "import_statement":
            for name in node.children_by_field_name("name"):
                ref, alias = _alias(name)
                yield _edge(path, node, ref, "import", language, files, packages,
                            bindings=(alias if alias != ref else ref.split(".")[0],))
        elif language == "python" and node.type == "import_from_statement":
            ref = text(node.child_by_field_name("module_name"))
            imported = tuple(_alias(name) for name in node.children_by_field_name("name"))
            if any(child.type == "wildcard_import" for child in node.named_children):
                imported = (("*", "*"),)
            base = _edge(path, node, ref, "from", language, files, packages,
                         tuple(a for a, _ in imported), tuple(b for _, b in imported))
            children = []
            if base.target is None or base.target.endswith("/__init__.py"):
                for name, alias in imported:
                    if name != "*":
                        prefix = ref if ref.endswith(".") else ref + "."
                        child = _edge(path, node, prefix + name, "from_submodule", language, files, packages,
                                      bindings=(alias,))
                        if child.target:
                            children.append(child)
            if (not children or base.target) and base.target != path:
                imported_modules = {binding for child in children for binding in child.bindings}
                yield base.model_copy(update={
                    "symbols": tuple(name for name, alias in imported if alias not in imported_modules),
                    "bindings": tuple(alias for _, alias in imported if alias not in imported_modules),
                })
            yield from children
        elif language == "python" and node.type == "call" and text(node.child_by_field_name("function")) in {
            "__import__", "importlib.import_module",
        }:
            yield _edge(path, node, None, "dynamic_import", language, files, packages)
        elif language == "javascript" and node.type in {"import_statement", "export_statement"}:
            literal = node.child_by_field_name("source")
            if literal is None:
                continue
            names, bindings = [], []
            for child in walk(node):
                if child.type in {"import_specifier", "export_specifier"}:
                    name, alias = _alias(child)
                    names.append(name)
                    if node.type == "import_statement":
                        bindings.append(alias)
                elif child.type == "namespace_import":
                    if child.named_children:
                        bindings.append(text(child.named_children[-1]))
                elif child.type == "import_clause" and child.named_children and child.named_children[0].type == "identifier":
                    names.append("default")
                    bindings.append(text(child.named_children[0]))
            yield _edge(path, node, _literal(literal), node.type, language, files, packages,
                        tuple(names), tuple(bindings))
        elif language == "javascript" and node.type == "call_expression" and text(node.child_by_field_name("function")) in {
            "require", "import", "require.resolve",
        }:
            function = text(node.child_by_field_name("function"))
            args = node.child_by_field_name("arguments")
            value = args.named_children[0] if args and len(args.named_children) == 1 else None
            symbols, bindings = _require_bindings(node) if function == "require" else ((), ())
            yield _edge(path, node, _literal(value) if function != "require.resolve" else None,
                        function, language, files, packages, symbols, bindings)


def scan_file(path, payload):
    kind = kind_of(path)
    language = LANGUAGES.get(PurePosixPath(path).suffix.lower())
    if language is None or kind == "manifest":
        return FileAnalysis(path=path, kind=kind), None
    source = payload.decode("utf-8")
    root = parse(source, language)
    findings = migration_findings(source, language)
    semantic = ()
    if language == "python" and not any(
        node.type == "future_import_statement" and "division" in text(node) for node in root.named_children
    ) and any(node.type == "binary_operator" and text(node.child_by_field_name("operator")) == "/" for node in walk(root)):
        semantic = ("Python 2 division needs operand-type review.",)
    exports, module_format = interfaces(root, language)
    return FileAnalysis(path=path, language=language, kind=kind, findings=findings, semantic_review=semantic,
                        exports=exports, module_format=module_format, syntax_valid=not root.has_error), root
