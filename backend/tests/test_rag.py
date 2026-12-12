"""
Phase 3 tests. Use an in-memory Qdrant and the fake HashEmbedder, so they
run offline with no Docker, no model download, no API key.
"""

from unittest.mock import patch, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.rag.chunker import chunk_file
from app.rag.embedder import HashEmbedder
from app.rag.store import CodeStore
from app.rag.retrieve import index_files, retrieve_context, format_context
from app.agent.graph import build_graph

PY_FILE = '''import os

def fetch_user(user_id):
    cache = {}
    return cache.get(user_id)

def add(a, b):
    return a + b
'''

JS_FILE = '''var UserList = function(id) {
  this.id = id;
};

UserList.prototype.render = function() {
  return this.id;
};
'''

MATH_FILE = '''def multiply_matrix(a, b):
    return [[sum(x * y for x, y in zip(r, c)) for c in zip(*b)] for r in a]
'''


def _fresh():
    return CodeStore(), HashEmbedder()


# ---------- chunker ----------

def test_python_chunks_follow_function_boundaries():
    chunks = chunk_file("a.py", PY_FILE)
    assert [c.start_line for c in chunks] == [3, 7]
    assert chunks[0].end_line == 5
    assert chunks[0].text.startswith("def fetch_user")


def test_imports_are_skipped():
    chunks = chunk_file("a.py", PY_FILE)
    assert all("import os" not in c.text for c in chunks)


def test_js_prototype_assignments_become_chunks():
    chunks = chunk_file("a.js", JS_FILE)
    assert any("UserList.prototype.render" in c.text for c in chunks)


def test_unknown_extension_gives_no_chunks():
    assert chunk_file("notes.txt", "hello world, not code at all") == []


def test_big_class_is_split_into_methods():
    methods = "\n".join(
        f"    def method_{i}(self):\n        return {i} + {i} + {i} + {i}\n" for i in range(120)
    )
    chunks = chunk_file("big.py", f"class Big:\n{methods}")
    assert len(chunks) > 10
    assert all(len(c.text) <= 1500 for c in chunks)


# ---------- store + retrieval ----------

def test_retrieval_returns_the_relevant_file_first():
    store, emb = _fresh()
    index_files("r1", {"users.py": PY_FILE, "math.py": MATH_FILE}, store, emb)

    hits = retrieve_context("r1", "def get_user(user_id): cache = {} return cache.get(user_id)", k=2, store=store, embedder=emb)

    assert hits[0]["file_path"] == "users.py"
    assert "fetch_user" in hits[0]["text"]


def test_reindexing_replaces_instead_of_duplicating():
    store, emb = _fresh()
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    first = store.count("r1")
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    assert store.count("r1") == first


def test_reindexing_drops_deleted_files():
    store, emb = _fresh()
    index_files("r1", {"users.py": PY_FILE, "math.py": MATH_FILE}, store, emb)
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    hits = retrieve_context("r1", "multiply_matrix zip sum", k=5, store=store, embedder=emb)
    assert all(h["file_path"] != "math.py" for h in hits)


def test_repos_do_not_leak_into_each_other():
    store, emb = _fresh()
    index_files("repo-a", {"users.py": PY_FILE}, store, emb)
    index_files("repo-b", {"math.py": MATH_FILE}, store, emb)
    hits = retrieve_context("repo-b", "fetch_user cache user_id", k=5, store=store, embedder=emb)
    assert all(h["file_path"] == "math.py" for h in hits)


def test_unknown_repo_returns_nothing():
    store, emb = _fresh()
    assert retrieve_context("never-indexed", "anything", store=store, embedder=emb) == []


def test_code_being_migrated_is_not_returned_as_its_own_context():
    store, emb = _fresh()
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    hits = retrieve_context("r1", PY_FILE, k=5, store=store, embedder=emb)
    assert hits == []


def test_format_context_includes_file_and_lines():
    out = format_context([{"file_path": "a.py", "start_line": 3, "end_line": 5, "text": "def f(): pass"}])
    assert "a.py (lines 3-5)" in out and "def f(): pass" in out


# ---------- agent integration ----------

def _llm_mock():
    llm = MagicMock()
    msg = MagicMock()
    msg.content = "```js\nlet x = 1;\n```"
    llm.invoke.return_value = msg
    structured = MagicMock()
    structured.invoke.return_value = MagicMock(verdict="approve", critique="ok")
    llm.with_structured_output.return_value = structured
    return llm


def _state(repo_id=""):
    return {
        "source_code": "var x = 1;", "language": "javascript",
        "findings": [{"rule_id": "legacy-var", "message": "use let", "line": 1}],
        "repo_id": repo_id, "context": "",
        "proposed_code": "", "critique": "", "verdict": "",
        "revision_count": 0, "final_code": "", "explanation": "",
    }


def test_retrieved_context_reaches_the_propose_prompt():
    llm = _llm_mock()
    hit = {"file_path": "style.js", "start_line": 1, "end_line": 2, "text": "const userName = 'x';"}
    with patch("app.agent.graph.get_llm", return_value=llm), \
         patch("app.agent.graph.retrieve_context", return_value=[hit]):
        build_graph().invoke(_state(repo_id="r1"))

    sent = " ".join(m.content for m in llm.invoke.call_args_list[0].args[0])
    assert "const userName = 'x';" in sent
    assert "style.js" in sent


def test_no_repo_id_means_no_retrieval_call():
    llm = _llm_mock()
    with patch("app.agent.graph.get_llm", return_value=llm), \
         patch("app.agent.graph.retrieve_context") as retrieve:
        result = build_graph().invoke(_state(repo_id=""))
    retrieve.assert_not_called()
    assert result["final_code"] == "let x = 1;"


def test_retrieval_failure_does_not_break_migration():
    llm = _llm_mock()
    with patch("app.agent.graph.get_llm", return_value=llm), \
         patch("app.agent.graph.retrieve_context", side_effect=RuntimeError("qdrant down")):
        result = build_graph().invoke(_state(repo_id="r1"))
    assert result["final_code"] == "let x = 1;"


# ---------- /index endpoint ----------

def test_index_endpoint():
    from app.api.routes import index as index_route
    app = FastAPI()
    app.include_router(index_route.router)
    store, emb = _fresh()

    with patch("app.rag.retrieve.get_store", return_value=store), \
         patch("app.rag.retrieve.get_embedder", return_value=emb):
        client = TestClient(app)
        resp = client.post("/index", json={
            "repo_id": "demo",
            "files": [{"path": "users.py", "content": PY_FILE}],
        })
        assert resp.status_code == 200
        assert resp.json() == {"repo_id": "demo", "files_indexed": 1, "chunks_indexed": 2}

        bad = client.post("/index", json={"repo_id": "demo", "files": []})
        assert bad.status_code == 200
        assert bad.json()["chunks_indexed"] == 0

def test_empty_index_does_not_initialize_bad_dimension():
    store, emb = _fresh()
    index_files("r1", {}, store, emb)
    assert not store.client.collection_exists(store.collection)
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    assert store.count("r1") == 2
    index_files("r1", {}, store, emb)
    assert store.count("r1") == 0


def test_failed_reindex_keeps_the_previous_successful_index():
    import pytest

    store, emb = _fresh()
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    with patch.object(store.client, "upsert", side_effect=RuntimeError("store write failed")):
        with pytest.raises(RuntimeError):
            index_files("r1", {"math.py": MATH_FILE}, store, emb)
    hits = retrieve_context("r1", "fetch cache user", store=store, embedder=emb)
    assert {hit["file_path"] for hit in hits} == {"users.py"}


def test_reindex_rejects_wrong_vector_count_or_dimensions():
    import pytest

    store, emb = _fresh()
    index_files("r1", {"users.py": PY_FILE}, store, emb)
    for vectors in ([], [[1.0]], [[1.0] * 64, [1.0] * 63], [[1.0], [1.0]]):
        with patch.object(emb, "embed", return_value=vectors):
            with pytest.raises(ValueError):
                index_files("r1", {"users.py": PY_FILE}, store, emb)
    assert store.count("r1") == 2


def test_formatted_context_is_bounded_even_when_hits_are_large():
    from app.rag.retrieve import MAX_CONTEXT_CHARS

    hit = {"file_path": "x" * 20_000, "start_line": 1, "end_line": 1, "text": "y" * 30_000}
    assert len(format_context([hit] * 100)) <= MAX_CONTEXT_CHARS


def test_published_snapshot_can_be_recovered_by_a_new_store():
    store, embedder = _fresh()
    index_files("repo", {"users.py": PY_FILE}, store, embedder)
    recovered = CodeStore(client=store.client)
    assert recovered.count("repo") == 2


def test_alias_update_failure_leaves_previous_index_active():
    import pytest

    store, embedder = _fresh()
    index_files("r1", {"users.py": PY_FILE}, store, embedder)
    with patch.object(store.client, "update_collection_aliases", side_effect=RuntimeError("Alias write failed")):
        with pytest.raises(RuntimeError):
            index_files("r1", {"math.py": MATH_FILE}, store, embedder)
    assert store.count("r1") == 2
