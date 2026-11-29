"""
Global pytest configuration and fixtures.

Problem: app/agent/llm.py calls load_dotenv() at import time, which injects
QDRANT_URL from .env into os.environ before any test fixture can clear it.
Since test modules import graph.py → llm.py at collection time, we must remove
QDRANT_URL at the earliest possible pytest hook (pytest_configure) — before any
test body or even fixture setup runs.

autouse fixture → every test benefits automatically.
"""

import os
import pytest


def pytest_configure(config):
    """
    Strip Qdrant/embedder env vars at collection time, before any module
    imports happen. This runs before any fixtures or test code.
    """
    os.environ.pop("QDRANT_URL", None)
    os.environ["EMBEDDER"] = "hash"


@pytest.fixture(autouse=True)
def _offline_rag_env(monkeypatch):
    """
    Per-test: keep QDRANT_URL absent and EMBEDDER=hash, and reset the
    module-level singletons so each test gets a fresh in-memory store.

    - No QDRANT_URL  → CodeStore() uses QdrantClient(":memory:")
    - EMBEDDER=hash  → get_embedder() returns HashEmbedder (no model download)
    """
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.setenv("EMBEDDER", "hash")

    # Reset cached singletons so they're rebuilt fresh for every test.
    import app.rag.store as _store_mod
    import app.rag.embedder as _emb_mod

    _store_mod._cached = None
    _emb_mod._cached = None

    yield

    # Teardown: clear singletons again so the next test starts clean.
    _store_mod._cached = None
    _emb_mod._cached = None
