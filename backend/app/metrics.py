"""
Records every migration in a small SQLite file and computes the headline
numbers. stdlib only, no server. (Postgres replaces this later.)

Definitions, so the numbers can be defended in an interview:
  verification_pass_rate = verified / (verified + failed + timeout)
      Only migrations that had tests AND ran in a working sandbox count.
      'skipped' (no tests) and 'error' (sandbox broke) are left out,
      because neither says anything about the migration's quality.
  first_attempt_approval_rate = migrations where the critic approved on the
      first try / all migrations. (revisions == 1 means exactly that.)
"""

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "metrics.db"
RATED = ("verified", "failed", "timeout")


def _connect() -> sqlite3.Connection:
    path = Path(os.environ.get("METRICS_DB") or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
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
    return conn


def record_migration(language, repo_id, findings_fixed, revisions, status,
                     tests_run=None, tests_failed=None, duration_s=None):
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO migrations (created_at, language, repo_id, findings_fixed, revisions,"
            " status, tests_run, tests_failed, duration_s) VALUES (?,?,?,?,?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), language, repo_id, findings_fixed,
             revisions, status, tests_run, tests_failed, duration_s))


def _rate(num, den):
    return round(num / den, 4) if den else None


def _stats(rows):
    by_status = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    rated = sum(by_status.get(s, 0) for s in RATED)
    return {
        "total_migrations": len(rows),
        "by_status": by_status,
        "verification_pass_rate": _rate(by_status.get("verified", 0), rated),
        "first_attempt_approval_rate": _rate(sum(1 for r in rows if r["revisions"] == 1), len(rows)),
    }


def summary() -> dict:
    with closing(_connect()) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT language, revisions, status FROM migrations")]
    out = _stats(rows)
    out["by_language"] = {
        lang: _stats([r for r in rows if r["language"] == lang])
        for lang in sorted({r["language"] for r in rows})
    }
    return out