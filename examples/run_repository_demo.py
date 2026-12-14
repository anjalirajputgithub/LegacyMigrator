"""Run the same repository API calls in both live and plan-only demonstrations."""

import argparse
from io import BytesIO
import json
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=("python", "javascript"))
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan-only", action="store_true", help="Skip Docker execution and all model calls.")
    args = parser.parse_args()
    source = EXAMPLES / args.language
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for file in sorted(source.rglob("*")):
            if file.is_file() and file.suffix in {".py", ".cjs"}:
                archive.write(file, file.relative_to(source).as_posix())
    base = args.api.rstrip("/")
    analysis = call(base, "/repositories/analyze/zip", buffer.getvalue(), archive=True)
    key = {"repository_id": analysis["repository_id"]}
    plan = call(base, "/repositories/plan", key)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, obj in (("analysis", analysis), ("plan", plan)):
        (args.output / f"{name}.json").write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    print("Mode:", "plan only (no runtime or LLM)" if args.plan_only else "live Groq generation with Docker verification")
    print("Dependency-first order:", " → ".join(plan["order"]))
    print("Planned edits:", ", ".join(plan["migration_files"]))
    if args.plan_only:
        return
    report = call(base, "/repositories/migrate", {**key, "plan_id": plan["plan_id"],
        "source_sha256": plan["source_sha256"], "options": {"max_differential_cases": 9, "max_execution_s": 240}})
    prefix = f"/repositories/{key['repository_id']}/artifacts"
    for artifact, identifier in report["artifacts"].items():
        (args.output / ARTIFACTS[artifact]).write_bytes(call(base, f"{prefix}/{identifier}", download=True))
    print(f"Migration {report['status']}, verification {report['verification']['status']}.")
    print(f"LLM requests {report['llm_requests']}, repository repairs {len(report['repair_history'])}.")
    print(f"Evidence and artifacts saved in {args.output}.")
    if report["status"] not in {"completed", "no_changes"}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
