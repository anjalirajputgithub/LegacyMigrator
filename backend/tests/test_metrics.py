import pytest

from app import metrics


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DB", str(tmp_path / "m.db"))


def _rec(status, language="python", revisions=1):
    metrics.record_migration(language, None, 1, revisions, status)


def test_empty_database_has_no_rates():
    s = metrics.summary()
    assert s["total_migrations"] == 0
    assert s["verification_pass_rate"] is None
    assert s["first_attempt_approval_rate"] is None


def test_pass_rate_only_counts_migrations_that_were_actually_tested():
    for status in ("verified", "verified", "verified", "failed", "skipped", "error"):
        _rec(status)
    s = metrics.summary()
    assert s["total_migrations"] == 6
    assert s["verification_pass_rate"] == 0.75   # 3 / (3 verified + 1 failed)
    assert s["by_status"] == {"verified": 3, "failed": 1, "skipped": 1, "error": 1}


def test_timeout_counts_against_the_pass_rate():
    _rec("verified")
    _rec("timeout")
    assert metrics.summary()["verification_pass_rate"] == 0.5


def test_only_skipped_and_error_means_no_rate():
    _rec("skipped")
    _rec("error")
    assert metrics.summary()["verification_pass_rate"] is None


def test_first_attempt_approval_rate():
    for attempts, first_verdict in ((1, "approve"), (1, "approve"), (2, "revise"), (2, None)):
        metrics.record_migration("python", None, 1, attempts, "verified",
                                 attempts=attempts, first_attempt_verdict=first_verdict)
    assert metrics.summary()["first_attempt_approval_rate"] == 0.5


def test_per_language_breakdown():
    _rec("verified", "python")
    _rec("failed", "python")
    _rec("verified", "javascript")
    by = metrics.summary()["by_language"]
    assert by["python"]["verification_pass_rate"] == 0.5
    assert by["javascript"]["verification_pass_rate"] == 1.0
    assert by["javascript"]["total_migrations"] == 1

def test_does_not_infer_approval_from_revision_count():
    _rec("verified", revisions=1)
    metrics.record_migration("python", None, 0, 1, "skipped", findings_before=1, findings_after=1,
                             migration_status="needs_review", reviewer_verdict="revise",
                             first_attempt_verdict="revise", attempts=1, repairs=0,
                             migration_duration_s=0.25, llm_request_count=2)
    stats = metrics.summary()
    assert stats["total_migrations"] == 2
    assert stats["first_attempt_approval_rate"] == 0
    assert stats["reviewer_approval_rate"] == 0
    assert stats["issue_resolution_rate"] == 0
    assert stats["manual_review_rate"] == 1


def test_existing_database_is_migrated_additively(tmp_path, monkeypatch):
    import sqlite3

    old_db = tmp_path / "old.db"
    monkeypatch.setenv("METRICS_DB", str(old_db))
    with sqlite3.connect(old_db) as conn:
        conn.execute("""CREATE TABLE migrations (
            id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, language TEXT NOT NULL,
            repo_id TEXT, findings_fixed INTEGER NOT NULL, revisions INTEGER NOT NULL,
            status TEXT NOT NULL, tests_run INTEGER, tests_failed INTEGER, duration_s REAL
        )""")
        conn.execute("INSERT INTO migrations VALUES (1, '2026-01-01', 'python', NULL, 5, 1, 'verified', 1, 0, 0.1)")

    metrics.record_migration("python", None, 1, 2, "verified", 1, 0, 0.2,
                             findings_before=2, findings_after=1, migration_status="completed",
                             reviewer_verdict="approve", first_attempt_verdict="revise",
                             attempts=2, repairs=1, migration_duration_s=1.5, llm_request_count=4)
    stats = metrics.summary()
    assert stats["total_migrations"] == 2
    assert stats["findings_fixed"] == 1 and stats["issue_resolution_rate"] == 0.5
    assert stats["reviewer_approval_rate"] == 1 and stats["first_attempt_approval_rate"] == 0
    assert stats["repair_attempts"] == 1 and stats["llm_request_count"] == 4
    assert stats["average_migration_duration_s"] == 1.5
    with sqlite3.connect(old_db) as conn:
        assert conn.execute("SELECT findings_fixed FROM migrations WHERE id = 1").fetchone() == (5,)
