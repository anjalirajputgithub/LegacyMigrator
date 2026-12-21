"""Run `python -m benchmarks --help` from the repository root."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import monotonic, process_time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from dotenv import load_dotenv
from filelock import FileLock, Timeout
from app.analyzer.validation import SyntaxCheckUnavailable
from app.diagnostics import safe_diagnostic
from app.repository.artifacts import render_artifacts
from app.sandbox.docker_runner import IMAGES, docker_resource_error, python2_image

from .cases import STRATEGIES, VERSION, corpus
from .evaluation import evaluate, repository_inputs, static
from .public import PUBLIC, public_case
from .results import Ledger, export, write_json


def rss():
    try:
        import resource
    except ImportError:
        return None
    amount = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return amount if sys.platform == "darwin" else amount * 1024


def arguments(argv):
    parser = argparse.ArgumentParser(description="Evaluate LegacyMigrator with a versioned independent oracle.")
    parser.add_argument("mode", choices=["smoke", "run", "public"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append", help="Restrict corpus to selected case IDs. Repeat to select more.")
    parser.add_argument("--strategy", choices=STRATEGIES, action="append")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-llm-requests", type=int, default=0, help="Cumulative cap across resumes. Increase to continue.")
    parser.add_argument("--input-price-per-million", type=float)
    parser.add_argument("--output-price-per-million", type=float)
    parser.add_argument("--public-offline", action="store_true", help="Only analyze and plan pinned repositories.")
    parser.add_argument("--upstream-checkout", type=Path, help="Use a pinned local Git checkout for one public case.")
    args = parser.parse_args(argv)
    if args.max_llm_requests < 0 or not 0 <= args.seed <= 2**32 - 1:
        parser.error("The budget must be nonnegative and the seed must fit an unsigned 32-bit integer.")
    prices = [args.input_price_per_million, args.output_price_per_million]
    if any(price is not None and not (0 <= price < float("inf")) for price in prices):
        parser.error("Prices must be finite and nonnegative.")
    if args.upstream_checkout and (args.mode != "public" or len(args.case or []) != 1):
        parser.error("A local checkout requires a single public case.")
    return args


def _account(row, ledger, key, configuration):
    records = [item["usage"] for item in ledger.data["requests"] if item["key"] == key]
    known = [item for item in records if item and {"input_tokens", "output_tokens"} <= item.keys()]
    tokens_in = sum(item["input_tokens"] for item in known)
    tokens_out = sum(item["output_tokens"] for item in known)
    prices = configuration["prices_per_million_usd"]
    row.update(llm_requests=len(records), requests_with_token_usage=len(known), input_tokens=tokens_in,
               output_tokens=tokens_out, estimated_cost_usd=(tokens_in * prices[0] + tokens_out * prices[1]) / 1e6
               if len(known) == len(records) and all(price is not None for price in prices) else None)


def _trial(case, strategy, ledger, configuration, directory):
    key = f"{strategy}-{case.id}"
    row = {"case": case.id, "language": case.language, "strategy": strategy, "unsupported": case.unsupported,
           "differential_checks": len(case.differential), "provenance": case.provenance or None}
    cpu = process_time()
    if strategy == "smoke":
        try:
            result = static(case, case.source)
        except SyntaxCheckUnavailable as error:
            result = {"syntax_valid": None, "infrastructure_error": True, "reason": str(error)}
        if len(case.source) > 1:
            _, analysis, plan = repository_inputs(case)
            result.update(plan=plan.model_dump(mode="json"), detected_files=len(analysis.files),
                          excluded=[item.model_dump(mode="json") for item in analysis.excluded])
        return {**row, **result, "host_cpu_s": process_time() - cpu, "process_peak_rss_bytes": rss(), "status": "static_only",
                "unit": "not_run", "differential": "not_run", "reason": result.get("reason") or "Original source analyzed in target syntax mode."}, False
    from app.agent.llm import provider_failure
    from .strategies import GroqBudget, migrate

    started = monotonic()
    budget = GroqBudget(ledger, key)
    try:
        candidate, evidence, repository = migrate(case, strategy, budget, configuration["seed"])
    except Exception as error:
        candidate, repository = None, None
        evidence = {"reason": provider_failure(error) or f"{type(error).__name__}: experiment could not produce a candidate.",
                    "infrastructure_error": True, "manual_review": True}
    row["migration_s"] = monotonic() - started
    if candidate is not None:
        row.update(evaluate(case, candidate))
        folder = directory / key
        folder.mkdir(exist_ok=True)
        write_json(folder / "candidate.json", candidate)
        if repository is not None:
            artifacts = render_artifacts(repository.report, repository_inputs(case)[0].files,
                                         repository.candidate, repository.original_observations)
            for name, data in artifacts.items():
                extension = {"patch": "patch", "archive": "zip", "json": "json",
                             "markdown": "md", "characterization": "json"}[name]
                (folder / f"{name}.{extension}").write_bytes(data)
    else:
        row["status"] = "infrastructure_error" if evidence.get("infrastructure_error") else "no_candidate"
    for name, value in evidence.items():
        if name in {"manual_review", "infrastructure_error"}:
            row[name] = bool(row.get(name) or value)
        elif value is not None:
            row[name] = value
    row["host_cpu_s"] = process_time() - cpu
    row["process_peak_rss_bytes"] = rss()
    row["rag_context_requests"] = budget.rag_context_requests
    if row.get("repair_attempted"):
        row["repair_success"] = bool(row.get("internal_repair_passed") and row.get("unit") == row.get("differential") == "pass")
    if budget.rate_limited:
        row["reason"] = "Groq rate limit reached (HTTP 429). Case will retry on resume with remaining budget."
        row["status"] = "infrastructure_error"
    _account(row, ledger, key, configuration)
    return row, budget.rate_limited


def run(args, cases, strategies, configuration):
    args.output.mkdir(parents=True, exist_ok=True)
    with FileLock(args.output / "run.lock", timeout=0):
        ledger = Ledger(args.output, configuration, args.max_llm_requests)
        entries = [(case, strategy) for case in cases for strategy in strategies]
        rows = []
        for case, strategy in entries:
            checkpoint = args.output / f"row-{strategy}-{case.id}.json"
            if checkpoint.exists():
                rows.append(json.loads(checkpoint.read_text(encoding="utf-8")))
                continue
            if strategy != "smoke":
                from .strategies import request_allowance

                if request_allowance(case, strategy) > ledger.remaining:
                    break
            row, retryable = _trial(case, strategy, ledger, configuration, args.output)
            rows.append(row)
            if not retryable:
                write_json(checkpoint, row)
            if retryable:
                break
        report = export(args.output, configuration, rows, ledger.data["started_utc"], len(entries), ledger.count)
        print(f"Recorded {report['recorded_rows']}/{len(entries)} rows with {ledger.count} reserved requests. {args.output / 'report.md'}")
        if len(rows) < len(entries):
            print("Run incomplete. Resume with the same options and a sufficient cumulative request budget.")


def main(argv=None):
    load_dotenv(ROOT / ".env")
    args = arguments(argv)
    try:
        public = args.mode == "public"
        smoke = args.mode == "smoke" or args.public_offline
        selected = args.case or (list(PUBLIC) if public else None)
        available = PUBLIC if public else {case.id: case for case in corpus()}
        if selected and (len(selected) != len(set(selected)) or set(selected) - available.keys()):
            raise ValueError(f"Select unique case IDs from {', '.join(available)}.")
        cases = ([public_case(key, args.upstream_checkout) for key in selected] if public else
                 [available[key] for key in selected] if selected else list(available.values()))
        strategies = ["smoke"] if smoke else list(dict.fromkeys(args.strategy or (["D"] if public else STRATEGIES)))
        model = None
        if not smoke:
            if not os.getenv("GROQ_API_KEY", "").strip():
                raise ValueError("GROQ_API_KEY is missing. Use smoke or public --public-offline for static measurements.")
            if args.max_llm_requests == 0:
                raise ValueError("Set a positive --max-llm-requests for live runs.")
            if reason := docker_resource_error():
                raise ValueError(reason)
            from app.agent.llm import provider_settings

            model = provider_settings().model
        configuration = {
            "benchmark_version": VERSION, "mode": "public-static" if public and smoke else args.mode,
            "model": model, "temperature": None if smoke else 0,
            "seed": args.seed, "cases": [case.id for case in cases], "strategies": strategies,
            "corpus_sha256": sha256(json.dumps([asdict(case) for case in cases], sort_keys=True).encode()).hexdigest(),
            "prices_per_million_usd": [args.input_price_per_million, args.output_price_per_million],
            "embedder": None if smoke else os.getenv("EMBEDDER", "fastembed"),
            "runtime_images": {**IMAGES, "python2.7": python2_image()},
            "rag_store": None if smoke else ("remote" if os.getenv("QDRANT_URL") else "in_memory"),
            "python2_enabled": os.getenv("CHARACTERIZATION_ENABLE_PYTHON2", "").strip().lower() in {"1", "true", "yes"},

        }
        run(args, cases, strategies, configuration)
    except (OSError, ValueError, Timeout, RuntimeError) as error:
        print(safe_diagnostic(str(error), 1000), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
