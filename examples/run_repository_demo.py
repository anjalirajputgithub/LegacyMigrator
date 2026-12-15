"""Run the same repository API calls in both live and plan-only demonstrations."""

import argparse
from io import BytesIO
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile

EXAMPLES = Path(__file__).with_name("repository")
ARTIFACTS = {
    "patch": "migration.patch",
    "archive": "candidate.zip",
    "json": "report.json",
    "markdown": "report.md",
    "characterization": "original-observations.json",
}


def call(base, path, data=None, *, archive=False, download=False):
    body = data if archive else json.dumps(data).encode("utf-8") if data is not None else None
    headers = {"Content-Type": "application/zip" if archive else "application/json"}
    try:
        with urlopen(Request(base + path, data=body, headers=headers), timeout=330) as response:
            return response.read() if download else json.load(response)
    except HTTPError as error:
        raise SystemExit(f"{path} returned HTTP {error.code}: {error.read(400).decode(errors='replace')}") from None
    except (OSError, URLError) as error:
        raise SystemExit(f"Could not reach the local LegacyMigrator API at {base}: {error.reason if isinstance(error, URLError) else error}") from None


SEEDS = {
    "python": ("shop/pricing.py", "def unit_price(total, units):\n    return total / units + 0\n"),
    "javascript": ("pricing.cjs", "function eligible(value) { return value === 1; }\nmodule.exports = { eligible };\n"),
}


def show_report(report):
    verification = report["verification"]
    print(f"Migration {report['status']}, verification {verification['status']}.")
    for title, key in (("Characterization", "characterization_counts"), ("Comparisons", "comparison_counts")):
        counts = report.get(key, {})
        if counts:
            print(f"{title} — " + ", ".join(f"{name.replace('_', ' ')} {value}" for name, value in counts.items()))
    print(f"LLM requests {report['llm_requests']}, file repairs {report.get('file_repair_attempts', 'unavailable')}, "
          f"repository repairs {len(report['repair_history'])}, remaining budget {report.get('remaining_repair_budget', 'unavailable')}.")
    for key in ("termination_reason", "repair_stop_reason"):
        if report.get(key):
            print(report[key])
    for issue in verification["issues"]:
        print(f"Verification: {issue}")
    example_sets = [verification["counterexamples"]]
    if report["repair_history"]:
        example_sets.insert(0, report["repair_history"][0]["before_verification"]["counterexamples"])
    for example in (example_sets[0] or example_sets[-1])[:3]:
        args = json.dumps(example["arguments"], ensure_ascii=True)[:140]
        print(f"{example['source_file']}::{example['function']}({args}) — {example['difference']['category']}; "
              "see report.json for expected and actual observations.")


def run_controlled(language, source, output):
    sys.path.insert(0, str(EXAMPLES.parent.parent / "backend"))
    from app.agent.llm import provider_settings
    from app.repository.artifacts import render_artifacts
    from app.repository.ingestion import ingest_zip
    from app.repository.models import MigrationOptions
    from app.repository.orchestrator import migrate_snapshot
    from app.repository.planner import analyze_snapshot, create_plan
    from app.repository.workspace import new_id
    from app.characterization.executor import runtime_info, candidate_runtime
    from app.sandbox.docker_runner import docker_resource_error
    import subprocess

    provider = provider_settings()
    if provider.name == "groq" and not os.getenv("GROQ_API_KEY"):
        raise SystemExit("GROQ_API_KEY is missing after loading the repository .env.")
    if problem := docker_resource_error():
        raise SystemExit(problem)
    original = runtime_info(language)
    if not original.enabled:
        raise SystemExit("Set CHARACTERIZATION_ENABLE_PYTHON2=1 for the trusted Python fixture.")
    for image in {original.image, candidate_runtime(language).image}:
        result = subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=5)
        if result.returncode:
            raise SystemExit(f"Required Docker image {image} is unavailable.")
    snapshot = ingest_zip(source)
    analysis = analyze_snapshot(new_id(), snapshot)
    plan = create_plan(analysis)
    print(f"Mode: controlled incorrect seed with live {provider.name} repair and real Docker verification")
    print("Dependency-first order:", " → ".join(plan.order))
    result = migrate_snapshot(snapshot, analysis, plan, MigrationOptions(max_differential_cases=9, max_execution_s=240),
                              controlled_seed=SEEDS[language])
    output.mkdir(parents=True, exist_ok=True)
    seed_path, seed_code = SEEDS[language]
    (output / "controlled-seed.json").write_text(json.dumps({"path": seed_path, "code": seed_code}, indent=2), encoding="utf-8")
    for name, obj in (("analysis", analysis), ("plan", plan)):
        (output / f"{name}.json").write_text(obj.model_dump_json(indent=2) + "\n", encoding="utf-8")
    for kind, payload in render_artifacts(result.report, snapshot.files, result.candidate,
                                          result.original_observations).items():
        (output / ARTIFACTS[kind]).write_bytes(payload)
    report = result.report.model_dump(mode="json")
    show_report(report)
    print(f"Evidence and artifacts saved in {output}.")
    if report["status"] != "completed":
        raise SystemExit(1)


def fixture_archive(language):
    source = EXAMPLES / language
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for file in sorted(source.rglob("*")):
            if file.is_file() and file.suffix in {".py", ".cjs"}:
                archive.write(file, file.relative_to(source).as_posix())
    return buffer.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=("python", "javascript"))
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-only", action="store_true", help="Skip Docker execution and all model calls.")
    mode.add_argument("--controlled-seed", action="store_true",
                      help="Run locally in-process with a known bad seed and live model repair.")
    args = parser.parse_args()
    payload = fixture_archive(args.language)
    if args.controlled_seed:
        return run_controlled(args.language, payload, args.output)
    base = args.api.rstrip("/")
    analysis = call(base, "/repositories/analyze/zip", payload, archive=True)
    key = {"repository_id": analysis["repository_id"]}
    plan = call(base, "/repositories/plan", key)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, obj in (("analysis", analysis), ("plan", plan)):
        (args.output / f"{name}.json").write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    print("Mode:", "plan only (no runtime or LLM)" if args.plan_only else "configured model generation with Docker verification")
    print("Dependency-first order:", " → ".join(plan["order"]))
    print("Planned edits:", ", ".join(plan["migration_files"]))
    if args.plan_only:
        return
    report = call(base, "/repositories/migrate", {**key, "plan_id": plan["plan_id"],
        "source_sha256": plan["source_sha256"], "options": {"max_differential_cases": 9, "max_execution_s": 240}})
    prefix = f"/repositories/{key['repository_id']}/artifacts"
    for artifact, identifier in report["artifacts"].items():
        (args.output / ARTIFACTS[artifact]).write_bytes(call(base, f"{prefix}/{identifier}", download=True))
    show_report(report)
    print(f"Evidence and artifacts saved in {args.output}.")
    if report["status"] not in {"completed", "no_changes"}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
