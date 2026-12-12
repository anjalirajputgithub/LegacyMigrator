"""Syntax checks compile or parse source without executing it."""

from collections import Counter
from dataclasses import dataclass, field
import os
import re
import subprocess

from app.analyzer.engine import analyze_code, get_lang_and_parser


class SyntaxCheckUnavailable(RuntimeError):
    pass


def check_syntax(source: str, language: str) -> list[str]:
    if language == "python":
        try:
            compile(source, "<migration>", "exec", dont_inherit=True)
        except SyntaxError as error:
            return [f"Python syntax error at line {error.lineno or 1}: {error.msg}"]
        return []

    _, parser = get_lang_and_parser(language)
    tree = parser.parse(source.encode("utf-8"))
    mode = "module" if any(node.type in ("import_statement", "export_statement")
                           for node in tree.root_node.named_children) else "commonjs"
    # Node's options can preload modules even for a syntax-only check.
    env = {name: os.environ[name] for name in ("PATH", "SystemRoot", "WINDIR") if name in os.environ}
    try:
        result = subprocess.run(
            ["node", "--check", f"--input-type={mode}"], input=source.encode("utf-8"),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SyntaxCheckUnavailable("JavaScript syntax checking requires a working Node.js 20+ installation.") from error
    if result.returncode == 0:
        return []
    diagnostic = result.stderr.decode("utf-8", errors="replace")
    error = re.search(r"^SyntaxError: (.+)$", diagnostic, re.MULTILINE)
    if not error:
        raise SyntaxCheckUnavailable("Node.js could not complete the syntax check.")
    location = re.search(r"^\[stdin\]:(\d+)", diagnostic, re.MULTILINE)
    line = location.group(1) if location else "unknown"
    return [f"JavaScript syntax error at line {line}: {error.group(1)}"]


@dataclass
class Validation:
    before: int
    after: int
    fixed: int
    remaining: list[dict]
    introduced: list[dict]
    syntax_valid: bool | None
    syntax_errors: list[str]
    resolved: list[dict] = field(default_factory=list)


def migration_findings(source: str, language: str) -> list[dict]:
    findings = analyze_code(source.encode("utf-8"), language, identities=True)
    return [finding for finding in findings if finding["rule_id"] != "parse-error"]


def compare_findings(before: list[dict], after: list[dict], syntax_errors: list[str],
                     syntax_valid: bool | None) -> Validation:
    def key(finding):
        return finding["rule_id"], finding.get("identity", finding.get("snippet", ""))

    unmatched = Counter(map(key, before))
    remaining, introduced = [], []
    for finding in after:
        identity = key(finding)
        if unmatched[identity]:
            unmatched[identity] -= 1
            remaining.append(finding)
        else:
            introduced.append(finding)
    resolved = []
    if syntax_valid:
        for finding in before:
            identity = key(finding)
            if unmatched[identity]:
                resolved.append(finding)
                unmatched[identity] -= 1
    return Validation(
        len(before), len(after), len(resolved),
        remaining, introduced, syntax_valid, syntax_errors, resolved,
    )
