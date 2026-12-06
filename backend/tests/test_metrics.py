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
    _rec("verified", revisions=1)
    _rec("verified", revisions=1)
    _rec("failed", revisions=2)
    _rec("failed", revisions=2)
    assert metrics.summary()["first_attempt_approval_rate"] == 0.5


def test_per_language_breakdown():
    _rec("verified", "python")
    _rec("failed", "python")
    _rec("verified", "javascript")
    by = metrics.summary()["by_language"]
    assert by["python"]["verification_pass_rate"] == 0.5
    assert by["javascript"]["verification_pass_rate"] == 1.0
    assert by["javascript"]["total_migrations"] == 1