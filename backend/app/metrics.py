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


def summary() -> dict:
    with closing(_connect()) as conn:
        conn.row_factory = sqlite3.Row
        rows = list(conn.execute("SELECT * FROM migrations"))
        characterization = _characterization_stats(conn)
    languages = defaultdict(list)
    for row in rows:
        languages[row["language"]].append(row)
    return {**_stats(rows), "by_language": {name: _stats(group) for name, group in sorted(languages.items())},
            "characterization": characterization}
