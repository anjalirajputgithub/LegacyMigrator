"""Generate reviewable artifacts from validated snapshots."""

from difflib import unified_diff
from io import BytesIO
import json
from html import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def unified_patch(original, candidate):
    output = []
    for path in sorted(original.keys() & candidate.keys()):
        if original[path] == candidate[path]:
            continue
        old = original[path].decode("utf-8").splitlines(keepends=True)
        new = candidate[path].decode("utf-8").splitlines(keepends=True)
        suffix = "\t" if " " in path else ""
        for line in unified_diff(old, new, "a/" + path + suffix, "b/" + path + suffix):
            if line.endswith("\n"):
                output.append(line)
            else:
                output.append(line + "\n\\ No newline at end of file\n")
    return "".join(output).encode("utf-8")


def candidate_zip(files):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for path, data in sorted(files.items()):
            archive.writestr(ZipInfo(path), data, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def markdown_report(report):
    facts = report.verification
    lines = [
        "# Repository migration", "", f"Outcome **{report.status}**.",
        f"Verification **{facts.status}**.", "",
        f"Decision: {escape(report.termination_reason)}",
        f"Repair stopped: {escape(report.repair_stop_reason)}", "",
        f"Original snapshot `{report.source_sha256}`", f"Candidate snapshot `{report.candidate_sha256}`", "",
        f"- Files analyzed {report.analysis.total_files}",
        f"- Resolved file changes {len(report.modified_files)}",
        f"- Unchanged files {len(report.unchanged_files)}",
        f"- Local dependency edges {report.plan.workload['dependency_edges']}",
        f"- LLM requests {report.llm_requests}",
        f"- File-level repairs {report.file_repair_attempts}",
        f"- Repository-level repairs {report.repository_repair_attempts}",
        f"- Remaining repository repair budget {report.remaining_repair_budget}",
        f"- Duration {report.duration_s:.3f} seconds",
        "", "## Migration plan", "",
    ]
    for batch in report.plan.batches:
        files = ", ".join(f"`{name}`" for name in batch.files)
        prerequisites = ", ".join(map(str, batch.depends_on)) or "none"
        lines.append(f"- Batch {batch.id} · {files} · prerequisite batches {prerequisites}" +
                     (" · circular dependency" if batch.cyclic else ""))
    lines.extend(["", "## Files", ""])
    for item in report.files:
        lines.append(f"- `{item.path}` · {item.status} · {escape(item.detail)}")
        lines.append(f"  - Findings before {item.findings_before}, after {item.findings_after}. "
                     f"Target syntax {item.syntax_valid}. File verification {item.file_verification or 'unavailable'}.")
        lines.extend("  - " + escape(change) for change in item.interface_changes)
    lines.extend(["", "## Verification", "", f"- Compared cases {facts.comparisons}",
                  f"- Regression cases {facts.regressions}", f"- Held-out failure {facts.heldout_failed}"])
    lines.extend(f"- {name.replace('_', ' ')} {value}"
                 for counts in (report.characterization_counts, report.comparison_counts) for name, value in counts.items())
    lines.extend(f"- {name} tests · {item['status']}" for name, item in facts.tests.items())
    for path, item in facts.entrypoints.items():
        lines.append(f"- `{path}` comparison · {item['status']}")
        for case in item.get("cases", ()):
            if case["status"] not in {"matched", "mismatched"}:
                detail = case.get("detail") or "No comparable observation."
                lines.append(f"  - Case `{case['case_id']}` · {case['status']} · {escape(detail)}")
    for item in facts.counterexamples:
        lines.append(f"- `{item['source_file']}` · case `{item['case_id']}` · "
                     f"{escape(item['difference']['detail'])}. See JSON for observed values.")
    lines.extend(["", "## Repository repair", ""])
    lines.extend(f"- Attempt {item['attempt']} · {item['status']} · " + ", ".join(item["files"])
                 for item in report.repair_history)
    lines.extend(["", "## Risks and limitations", ""])
    lines.extend("- " + escape(item) for item in (*report.plan.warnings, *facts.issues, *report.limitations))
    lines.extend(["", "## Artifacts", ""])
    lines.extend(f"- {name} · `{artifact_id}`" for name, artifact_id in report.artifacts.items())
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_artifacts(report, original, candidate, original_observations):
    return {
        "patch": unified_patch(original, candidate), "archive": candidate_zip(candidate),
        "json": (report.model_dump_json(indent=2) + "\n").encode("utf-8"), "markdown": markdown_report(report),
        "characterization": (json.dumps(original_observations, indent=2) + "\n").encode("utf-8"),
    }
