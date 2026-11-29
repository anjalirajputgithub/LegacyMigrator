"""
The two functions the rest of the app cares about:

    index_files(repo_id, {path: content})   -> store the codebase
    retrieve_context(repo_id, source_code)  -> find similar code from it
"""

from app.rag.chunker import chunk_file
from app.rag.embedder import get_embedder
from app.rag.store import get_store


def index_files(repo_id: str, files: dict[str, str], store=None, embedder=None) -> dict:
    store = store or get_store()
    embedder = embedder or get_embedder()

    chunks = []
    for path, content in files.items():
        chunks.extend(chunk_file(path, content))

    vectors = embedder.embed([c.text for c in chunks]) if chunks else []
    store.replace_repo(repo_id, chunks, vectors)
    return {"files_indexed": len(files), "chunks_indexed": len(chunks)}


def retrieve_context(repo_id: str, source_code: str, k: int = 3, store=None, embedder=None) -> list[dict]:
    store = store or get_store()
    embedder = embedder or get_embedder()

    vector = embedder.embed([source_code])[0]
    # fetch extra, because we drop chunks that are just the code being migrated
    hits = store.search(repo_id, vector, k + 3)
    hits = [h for h in hits if h["text"].strip() not in source_code]
    return hits[:k]


def format_context(hits: list[dict]) -> str:
    return "\n\n".join(
        f"// {h['file_path']} (lines {h['start_line']}-{h['end_line']})\n{h['text']}"
        for h in hits
    )