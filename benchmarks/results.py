"""Durable request accounting and report generation."""
import csv
import json
import math
import os
import statistics
from datetime import datetime, timezone
from html import escape
from pathlib import Path


def write_json(path, data):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temp, path)


class Ledger:
    def __init__(self, directory, configuration, budget):
        self.path = Path(directory) / "ledger.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.budget = budget
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {
            "configuration": configuration, "started_utc": datetime.now(timezone.utc).isoformat(), "requests": [],
        }
        if self.data["configuration"] != configuration:
            raise ValueError("Run configuration differs from the existing checkpoint. Use a new output directory.")
        self.save()

    def save(self):
        write_json(self.path, self.data)

    @property
    def count(self):
        return len(self.data["requests"])

    @property
    def remaining(self):
        return max(0, self.budget - self.count)

    def reserve(self, key):
        if self.remaining == 0:
            raise RuntimeError("The cumulative model request budget is exhausted.")
        self.data["requests"].append({"key": key, "usage": None})
        self.save()
        return self.count - 1

    def finish(self, position, usage):
        self.data["requests"][position]["usage"] = usage
        self.save()


def ratio(a, b):
    return a / b if b else None


def aggregate(rows):
    report = {}
    for strategy in sorted({row["strategy"] for row in rows}):
        group = [row for row in rows if row["strategy"] == strategy]
        assessed = [row for row in group if row.get("syntax_valid") is not None]
        evaluated = [row for row in group if row.get("differential") in {"pass", "fail"}]
        tested = [row for row in group if row.get("unit") in {"pass", "fail"}]
        migrations = [row["migration_s"] for row in group if row.get("migration_s") is not None]
        repairs = [row for row in group if row.get("repair_attempted")]
        findings = sum(row.get("legacy_issues", 0) for row in assessed)
        live = strategy != "smoke"
        attempts = sum(row["status"] in {"evaluated", "infrastructure_error", "no_candidate"} for row in group)
        behaviour = [row for row in evaluated if row.get("unit") in {"pass", "fail"}]
        cases = sum(row.get("differential_checks", 0) for row in group)
        passed = sum(row.get("differential_checks_passed", 0) for row in group)
        scored = sum(row.get("differential_checks_scored", 0) for row in group)
        ordered = sorted(migrations)
        report[strategy] = {
            "runs": len(group), "syntax_assessed": len(assessed),
            "target_syntax_validity": ratio(sum(row["syntax_valid"] is True for row in assessed), len(assessed)),
            "original_findings_with_syntax_result": findings,
            "legacy_issue_resolution_rate": ratio(sum(row.get("issues_resolved", 0) for row in assessed), findings) if live else None,
            "unit_test_pass_rate": ratio(sum(row.get("unit") == "pass" for row in tested), len(tested)),
            "differential_test_pass_rate": ratio(sum(row.get("differential") == "pass" for row in evaluated), len(evaluated)),
            "behavioural_correctness_rate": ratio(sum(row.get("unit") == row.get("differential") == "pass" for row in behaviour), len(behaviour)),
            "regression_rate": ratio(sum(row.get("differential") == "fail" for row in evaluated), len(evaluated)),
            "independent_verification_coverage": ratio(len(evaluated), attempts),
            "independent_checks_coverage": ratio(scored, cases) if live else None,
            "independent_checks_match_rate": ratio(passed, scored),
            "unsupported": sum(bool(row.get("unsupported")) or any(
                item["status"] == "unsupported" for item in row.get("checks", [])) for row in group),
            "infrastructure_failures": sum(bool(row.get("infrastructure_error") or row["status"] == "infrastructure_error") for row in group),
            "repair_success_rate": ratio(sum(bool(row.get("repair_success")) for row in repairs), len(repairs)),
            "repair_attempted_runs": len(repairs),
            "manual_review_rate": ratio(sum(bool(row.get("manual_review")) for row in group), attempts),
            "llm_requests": sum(row.get("llm_requests", 0) for row in group),
            "input_tokens_reported": sum(row.get("input_tokens", 0) for row in group),
            "output_tokens_reported": sum(row.get("output_tokens", 0) for row in group),
            "requests_with_token_usage": sum(row.get("requests_with_token_usage", 0) for row in group),
            "estimated_cost_usd": sum(row["estimated_cost_usd"] for row in group)
            if group and all(row.get("estimated_cost_usd") is not None for row in group) else None,
            "p50_migration_s": statistics.median(ordered) if ordered else None,
            "p95_migration_s": ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None,
            "host_cpu_s": sum(row.get("host_cpu_s", 0) for row in group),
            "process_peak_rss_bytes": max((row.get("process_peak_rss_bytes") or 0 for row in group), default=0) or None,
        }
    return report



def paired_comparisons(rows):
    """Compute effects only over case IDs assessed on both sides."""
    comparable = {
        (row["strategy"], row["case"]): row["unit"] == row["differential"] == "pass"
        for row in rows if row.get("unit") in {"pass", "fail"} and row.get("differential") in {"pass", "fail"}
    }
    pairs = {}
    for other in ("A", "B", "C", "D-no-static", "D-no-rag", "D-no-critique", "D-no-repair"):
        common = sorted(case for strategy, case in comparable if strategy == "D" and (other, case) in comparable)
        better = sum(comparable["D", case] and not comparable[other, case] for case in common)
        worse = sum(comparable[other, case] and not comparable["D", case] for case in common)
        pairs[other] = {"comparable_cases": len(common), "d_pass_other_fail": better, "other_pass_d_fail": worse,
                        "difference": ratio(better - worse, len(common))}
    return pairs

def _chart(path, summaries, choices):
    displayed = [(key, summaries[key]["behavioural_correctness_rate"]) for key in choices if key in summaries]
    content = ['<svg xmlns="http://www.w3.org/2000/svg" width="740" height="' + str(60 + len(displayed) * 40) + '">',
               '<rect width="100%" height="100%" fill="#ffffff"/>',
               '<g font-family="sans-serif" font-size="15" fill="#15263b">']
    if not any(value is not None for _, value in displayed):
        content.append('<text x="20" y="30">No behavioural measurements for these strategies.</text>')
    else:
        for i, (key, value) in enumerate(displayed):
            y = 30 + i * 40
            content.append(f'<text x="12" y="{y + 13}">{escape(key)}</text>')
            if value is not None:
                content.append(f'<rect x="210" y="{y}" width="{value * 430:.1f}" height="18" fill="#156c70"/>')
            label = f"{value:.1%}" if value is not None else "Unavailable"
            content.append(f'<text x="645" y="{y + 14}">{label}</text>')
    path.write_text("\n".join([*content, "</g></svg>"]) + "\n", encoding="utf-8")


def export(directory, configuration, rows, started, plan_size, requests):
    summary = aggregate(rows)
    pairs = paired_comparisons(rows)
    report = {
        "configuration": configuration, "started_utc": started,
        "planned_rows": plan_size, "recorded_rows": len(rows), "requests_reserved": requests,
        "summary": summary, "paired_against_d": pairs,
    }
    write_json(directory / "summary.json", report)
    write_json(directory / "results.json", {**report, "cases": rows})
    nested = {"checks", "plan", "provenance", "excluded", "reviewer_verdicts", "syntax_errors"}
    fields = sorted({key for row in rows for key in row if key not in nested})
    with (directory / "results.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields or ["case", "language", "status", "strategy"],
                                extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    lines = ["# Benchmark report", "", f"Started {started} UTC", "",
             f"Mode **{configuration['mode']}**. Recorded **{len(rows)}/{plan_size}** case/strategy rows.",
             f"Groq model **{configuration.get('model') or 'unused'}**. Reserved requests **{requests}**.", "",
             "| Strategy | Cases | Behavioural correctness | Infrastructure failures |",
             "| --- | ---: | ---: | ---: |"]
    for name, metrics in summary.items():
        rate = metrics["behavioural_correctness_rate"]
        lines.append(f"| {name} | {metrics['runs']} | {f'{rate:.1%}' if rate is not None else 'Unavailable'} | {metrics['infrastructure_failures']} |")
    lines += ["", "## Paired comparison with the complete pipeline", "",
              "| Alternative | Common scored cases | D minus alternative |", "| --- | ---: | ---: |"]
    for name, pair in pairs.items():
        rate = pair["difference"]
        lines.append(f"| {name} | {pair['comparable_cases']} | {f'{100 * rate:+.1f} pp' if rate is not None else 'Unavailable'} |")
    lines += ["", "## Cases requiring investigation", ""]
    investigation_start = len(lines)
    for row in rows:
        if row["strategy"] == "smoke" and row.get("syntax_valid") is True and not row.get("unsupported"):
            continue
        if row.get("differential") != "pass" or row.get("unit") == "fail" or row.get("manual_review"):
            detail = row.get("unsupported") or row.get("reason") or row["status"]
            safe = str(detail).replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")
            lines.append(f"- **{row['strategy']} / {row['case']}** — {safe}")
            for issue in row.get("syntax_errors", []):
                lines.append("  - " + str(issue).replace("<", "&lt;").replace(">", "&gt;"))
            for item in row.get("checks", []):
                if item["status"] != "pass":
                    lines.append(f"  - {item['suite']} input {item['index'] + 1}: {item['status']}. See results.json for the observation.")
    if len(lines) == investigation_start:
        lines.append("No cases were flagged for investigation in this run.")
    (directory / "report.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    _chart(directory / "baseline.svg", summary, ("A", "B", "C", "D"))
    _chart(directory / "ablation.svg", summary, ("D", "D-no-static", "D-no-rag", "D-no-critique", "D-no-repair"))
    return report
