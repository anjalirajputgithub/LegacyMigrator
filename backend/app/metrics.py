"""SQLite history and rates derived from recorded migration outcomes."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "metrics.db"
RATED = ("verified", "failed", "timeout")
OUTCOME_COLUMNS = {
    "findings_before": "INTEGER",
    "findings_after": "INTEGER",
    "migration_status": "TEXT",
    "reviewer_verdict": "TEXT",
    "first_attempt_verdict": "TEXT",
    "attempts": "INTEGER",
    "repairs": "INTEGER",
    "migration_duration_s": "REAL",
    "llm_request_count": "INTEGER",
}


def _connect() -> sqlite3.Connection:
    path = Path(os.environ.get("METRICS_DB") or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS migrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                language TEXT NOT NULL,
                repo_id TEXT,
                findings_fixed INTEGER NOT NULL,
                revisions INTEGER NOT NULL,
                status TEXT NOT NULL,
                tests_run INTEGER,
                tests_failed INTEGER,
                duration_s REAL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS characterization_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                language TEXT NOT NULL,
                status TEXT NOT NULL,
                functions_discovered INTEGER NOT NULL,
                supported_functions INTEGER NOT NULL,
                unsupported_functions INTEGER NOT NULL,
                generated_cases INTEGER NOT NULL,
                captured_cases INTEGER NOT NULL,
                nondeterministic_cases INTEGER NOT NULL,
                execution_errors INTEGER NOT NULL,
                llm_input_requests INTEGER NOT NULL,
                duration_s REAL NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS differential_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                kind TEXT NOT NULL,
                verification_attempts INTEGER NOT NULL,
                cases_generated INTEGER NOT NULL,
                eligible_cases INTEGER NOT NULL,
                matched_cases INTEGER NOT NULL,
                mismatched_cases INTEGER NOT NULL,
                held_out_planned INTEGER NOT NULL,
                held_out_matched INTEGER NOT NULL,
                held_out_failures INTEGER NOT NULL,
                evaluable INTEGER NOT NULL,
                regressions_detected INTEGER NOT NULL,
                repair_success INTEGER NOT NULL,
                repair_failure INTEGER NOT NULL,
                repair_attempts INTEGER NOT NULL,
                first_candidate_pass INTEGER,
                verification_duration_s REAL NOT NULL,
                migration_duration_s REAL,
                llm_calls INTEGER NOT NULL,
                infrastructure_errors INTEGER NOT NULL,
                unsupported_cases INTEGER NOT NULL,
                skipped_cases INTEGER NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS repository_migration_runs (
                run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL,
                verification TEXT NOT NULL, source_files INTEGER NOT NULL, planned_files INTEGER NOT NULL,
                changed_files INTEGER NOT NULL, findings_before INTEGER NOT NULL, findings_after INTEGER NOT NULL,
                dependency_edges INTEGER NOT NULL, cycles INTEGER NOT NULL, regression_cases INTEGER NOT NULL,
                repair_attempts INTEGER NOT NULL, successful_repairs INTEGER NOT NULL,
                unsupported_dependencies INTEGER NOT NULL, infrastructure_errors INTEGER NOT NULL,
                llm_requests INTEGER NOT NULL, duration_s REAL NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS repository_migration_files (
                run_id TEXT NOT NULL, status TEXT NOT NULL, findings_before INTEGER NOT NULL,
                findings_after INTEGER, llm_requests INTEGER NOT NULL
            )""")
            existing = {row[1] for row in conn.execute("PRAGMA table_info(migrations)")}
            for name, column_type in OUTCOME_COLUMNS.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE migrations ADD COLUMN {name} {column_type}")
    except Exception:
        conn.close()
        raise
    return conn


def record_migration(language, repo_id, findings_fixed, revisions, status, tests_run=None,
                     tests_failed=None, duration_s=None, *, findings_before=None,
                     findings_after=None, migration_status=None, reviewer_verdict=None,
                     first_attempt_verdict=None, attempts=None, repairs=None,
                     migration_duration_s=None, llm_request_count=None):
    with closing(_connect()) as conn, conn:
        conn.execute(
            """INSERT INTO migrations (
                created_at, language, repo_id, findings_fixed, revisions, status, tests_run, tests_failed,
                duration_s, findings_before, findings_after, migration_status, reviewer_verdict,
                first_attempt_verdict, attempts, repairs, migration_duration_s, llm_request_count
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), language, repo_id, findings_fixed, revisions, status,
             tests_run, tests_failed, duration_s, findings_before, findings_after, migration_status,
             reviewer_verdict, first_attempt_verdict, attempts, repairs, migration_duration_s,
             llm_request_count),
        )


def _rate(num, den):
    return round(num / den, 4) if den else None


def _stats(rows):
    statuses = Counter(row["status"] for row in rows)
    outcomes = Counter(row["migration_status"] for row in rows if row["migration_status"] is not None)
    reviews = [row["reviewer_verdict"] for row in rows if row["reviewer_verdict"] is not None]
    attempts = [row for row in rows if (row["attempts"] or 0) > 0]
    finding_rows = [row for row in rows if row["findings_before"] is not None]
    initial = sum(row["findings_before"] for row in finding_rows)
    fixed = sum(row["findings_fixed"] for row in finding_rows)
    durations = [row["migration_duration_s"] for row in rows if row["migration_duration_s"] is not None]
    return {
        "total_migrations": len(rows),
        "by_status": dict(statuses),
        "by_migration_status": dict(outcomes),
        "findings_before": initial,
        "findings_after": sum(row["findings_after"] or 0 for row in finding_rows),
        "findings_fixed": fixed,
        "findings_remaining": initial - fixed,
        "issue_resolution_rate": _rate(fixed, initial),
        "reviewer_approval_rate": _rate(reviews.count("approve"), len(reviews)),
        "first_attempt_approval_rate": _rate(sum(row["first_attempt_verdict"] == "approve" for row in attempts), len(attempts)),
        "verification_pass_rate": _rate(statuses["verified"], sum(statuses[status] for status in RATED)),
        "manual_review_rate": _rate(outcomes["needs_review"], sum(outcomes.values())),
        "repair_attempts": sum(row["repairs"] or 0 for row in rows),
        "llm_request_count": sum(row["llm_request_count"] or 0 for row in rows),
        "average_migration_duration_s": _rate(sum(durations), len(durations)),
    }


def record_characterization(dataset):
    with closing(_connect()) as conn, conn:
        conn.execute(
            """INSERT INTO characterization_attempts (
                created_at, language, status, functions_discovered, supported_functions, unsupported_functions,
                generated_cases, captured_cases, nondeterministic_cases, execution_errors, llm_input_requests,
                duration_s
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), dataset.language, dataset.status,
             len(dataset.functions), dataset.supported_functions, len(dataset.unsupported_functions),
             dataset.generated_cases, dataset.captured_cases, dataset.nondeterministic_cases,
             dataset.execution_errors, dataset.llm_input_requests, dataset.duration_s),
        )


def _characterization_stats(conn):
    return dict(conn.execute("""
        SELECT COUNT(*) as attempts, COALESCE(SUM(functions_discovered), 0) as functions_discovered,
               COALESCE(SUM(supported_functions), 0) as supported_functions,
               COALESCE(SUM(unsupported_functions), 0) as unsupported_functions,
               COALESCE(SUM(generated_cases), 0) as generated_cases,
               COALESCE(SUM(captured_cases), 0) as captured_cases,
               COALESCE(SUM(nondeterministic_cases), 0) as nondeterministic_cases,
               COALESCE(SUM(execution_errors), 0) as execution_errors,
               COALESCE(SUM(llm_input_requests), 0) as llm_input_requests,
               ROUND(AVG(duration_s), 4) as average_duration_s
        FROM characterization_attempts
    """).fetchone())


def record_differential(report, kind, generated, *, history=(), migration_duration_s=None,
                        llm_calls=0, decision=None, repair_count=0):
    attempts = [attempt for attempt in history if attempt.differential_status is not None]
    standalone = kind == "standalone"
    attempted_first = next((attempt for attempt in attempts if attempt.attempt == 1), None)
    first = (report.status == "equivalent_on_tested_inputs" if standalone else
             attempted_first.differential_status == "equivalent_on_tested_inputs" if attempted_first else None)
    tried_repair = any(attempt.repair_trigger == "differential" for attempt in history)
    success = tried_repair and report.status == "equivalent_on_tested_inputs" and decision == "completed"
    regression = bool(report.mismatched_cases or any(a.mismatched_cases for a in attempts))
    evaluable = bool(report.matched_cases or report.mismatched_cases or
                     any(a.matched_cases or a.mismatched_cases for a in attempts))
    with closing(_connect()) as conn, conn:
        conn.execute("""INSERT INTO differential_sessions (
            created_at, kind, verification_attempts, cases_generated, eligible_cases, matched_cases,
            mismatched_cases, held_out_planned, held_out_matched, held_out_failures, evaluable,
            regressions_detected, repair_success, repair_failure, repair_attempts, first_candidate_pass,
            verification_duration_s, migration_duration_s, llm_calls, infrastructure_errors, unsupported_cases, skipped_cases
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            datetime.now(timezone.utc).isoformat(), kind, 1 if standalone else len(attempts), generated,
            report.eligible_cases, report.matched_cases, report.mismatched_cases, report.holdout.planned,
            report.holdout.matched, int(report.holdout.status == "failed" or any(a.holdout_status == "failed" for a in attempts)),
            int(evaluable), int(regression), int(success), int(tried_repair and not success), repair_count, first,
            report.duration_s if standalone else sum(a.differential_duration_s for a in attempts),
            migration_duration_s, llm_calls, report.infrastructure_errors if standalone else sum(a.infrastructure_errors for a in attempts),
            report.unsupported_cases, report.skipped_cases,
        ))


def _differential_stats(conn):
    result = {}
    for kind in ("standalone", "migration"):
        row = dict(conn.execute("""
            SELECT COUNT(*) AS sessions, SUM(verification_attempts) AS verification_attempts,
                   SUM(cases_generated) AS generated_cases, SUM(eligible_cases) AS eligible_cases,
                   SUM(matched_cases) AS matched_cases, SUM(mismatched_cases) AS mismatched_cases,
                   SUM(held_out_planned) AS held_out_planned, SUM(held_out_matched) AS held_out_matched,
                   SUM(held_out_failures) AS held_out_failures, SUM(evaluable) AS evaluable_sessions,
                   SUM(regressions_detected) AS regressions_detected, SUM(repair_success) AS successful_repairs,
                   SUM(repair_failure) AS failed_repairs, AVG(repair_attempts) AS average_repair_attempts,
                   AVG(first_candidate_pass) AS first_attempt_pass_rate,
                   AVG(verification_duration_s) AS average_verification_duration_s,
                   AVG(migration_duration_s) AS average_migration_duration_s, SUM(llm_calls) AS llm_request_count,
                   SUM(infrastructure_errors) AS infrastructure_errors, SUM(unsupported_cases) AS unsupported_cases,
                   SUM(skipped_cases) AS skipped_cases
            FROM differential_sessions WHERE kind = ?
        """, (kind,)).fetchone())
        values = {key: value if value is not None or key.startswith(("average_", "first_")) else 0
                  for key, value in row.items()}
        values.update(
            match_rate=_rate(values["matched_cases"], values["matched_cases"] + values["mismatched_cases"]),
            regression_rate=_rate(values["regressions_detected"], values["evaluable_sessions"]),
            repair_success_rate=_rate(values["successful_repairs"], values["successful_repairs"] + values["failed_repairs"]),
        )
        result[kind] = values
    return result


def record_repository(report):
    with closing(_connect()) as conn, conn:
        insert_repository(conn, report)


def insert_repository(conn, report):
    inserted = conn.execute("""INSERT INTO repository_migration_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING""", (
        report.run_id, datetime.now(timezone.utc).isoformat(), report.status, report.verification.status,
        report.analysis.supported_source_files, len(report.plan.migration_files), len(report.modified_files),
        sum(report.analysis.findings_by_rule.values()),
        sum(item.findings_after if item.status == "migrated" and item.findings_after is not None else item.findings_before
            for item in report.files),
        report.plan.workload["dependency_edges"], len(report.plan.cycles),
        max([report.verification.regressions, *(finding["regressions"] for item in report.repair_history
            for finding in (item["before_verification"], item["verification"]) if finding)]),
        len(report.repair_history), sum(item["status"] == "accepted" for item in report.repair_history),
        sum(edge.status in {"external", "unresolved", "dynamic"} for edge in report.analysis.dependencies),
        report.verification.infrastructure_errors + sum(item.status == "infrastructure_error" for item in report.files),
        report.llm_requests, report.duration_s,
    ))
    if not inserted.rowcount:
        return
    conn.executemany("INSERT INTO repository_migration_files VALUES (?,?,?,?,?)", [
        (report.run_id, item.status, item.findings_before, item.findings_after, item.llm_requests)
        for item in report.files
    ])


def _repository_stats(conn):
    rows = list(conn.execute("SELECT * FROM repository_migration_runs"))
    counts = Counter(row["status"] for row in rows)
    verification = Counter(row["verification"] for row in rows)
    files = dict(conn.execute("SELECT status, COUNT(*) FROM repository_migration_files GROUP BY status").fetchall())
    totals = {key: sum(row[key] for row in rows) for key in (
        "source_files", "planned_files", "changed_files", "findings_before", "findings_after", "dependency_edges",
        "cycles", "regression_cases", "repair_attempts", "successful_repairs", "unsupported_dependencies",
        "infrastructure_errors", "llm_requests",
    )}
    return {"attempts": len(rows), "outcomes": dict(counts), "verification": dict(verification),
            "file_outcomes": files, **totals, "duration_s": sum(row["duration_s"] for row in rows),
            "migration_rate": _rate(totals["changed_files"], totals["planned_files"]),
            "repair_success_rate": _rate(totals["successful_repairs"], totals["repair_attempts"])}


def summary() -> dict:
    with closing(_connect()) as conn:
        conn.row_factory = sqlite3.Row
        rows = list(conn.execute("SELECT * FROM migrations"))
        characterization = _characterization_stats(conn)
        differential = _differential_stats(conn)
        repository = _repository_stats(conn)
    languages = defaultdict(list)
    for row in rows:
        languages[row["language"]].append(row)
    return {**_stats(rows), "by_language": {name: _stats(group) for name, group in sorted(languages.items())},
            "characterization": characterization, "differential": differential, "repository": repository}
