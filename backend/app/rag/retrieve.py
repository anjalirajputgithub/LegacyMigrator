"""Build repository snapshots and retrieve a bounded amount of style context."""

from app.rag.chunker import chunk_file
from app.rag.embedder import get_embedder
from app.rag.store import get_store, validate_vector

MAX_CONTEXT_CHARS = 5_000
MAX_CONTEXT_HITS = 8
MAX_CHUNKS = 10_000


def index_files(repo_id: str, files: dict[str, str], store=None, embedder=None) -> dict:
    store = store or get_store()
    chunks = []
    for path, content in files.items():
        chunks.extend(chunk_file(path, content))
        if len(chunks) > MAX_CHUNKS:
            raise ValueError("The repository exceeds the local index chunk limit.")

    if chunks:
        embedder = embedder or get_embedder()
        vectors = embedder.embed([chunk.text for chunk in chunks])
        store.replace_repo(repo_id, chunks, vectors, dimension=embedder.dim)
    else:
        store.replace_repo(repo_id, [], [])
    return {"files_indexed": len(files), "chunks_indexed": len(chunks)}


def retrieve_context(repo_id: str, source_code: str, k: int = 3, store=None, embedder=None) -> list[dict]:
    if k <= 0:
        return []
    store = store or get_store()
    if not store.count(repo_id):
        return []
    embedder = embedder or get_embedder()
    vectors = embedder.embed([source_code])
    if len(vectors) != 1:
        raise ValueError("Expected one embedding for the search query.")
    validate_vector(vectors[0], embedder.dim)
    limit = min(k, MAX_CONTEXT_HITS)
    hits = store.search(repo_id, vectors[0], limit + 3)
    return [hit for hit in hits if hit["text"].strip() not in source_code][:limit]


def format_context(hits: list[dict]) -> str:
    return "\n\n".join(
        f"// {hit['file_path'][:300]} (lines {hit['start_line']}-{hit['end_line']})\n{hit['text'][:1500]}"
        for hit in hits[:MAX_CONTEXT_HITS]
    )[:MAX_CONTEXT_CHARS]
