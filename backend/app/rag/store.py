"""
Thin wrapper over Qdrant. One collection holds every repo's chunks; each
point carries a `repo_id` in its payload and every query filters on it, so
repos never leak into each other's results.

Connection:
- QDRANT_URL set (e.g. http://localhost:6333) -> talks to your Docker Qdrant
- not set -> in-memory Qdrant (fine for dev/tests, wiped on restart)
"""

import os
import uuid

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance, FieldCondition, Filter, MatchValue, PointStruct, VectorParams,
)

from app.rag.chunker import Chunk


def _repo_filter(repo_id: str) -> Filter:
    return Filter(must=[FieldCondition(key="repo_id", match=MatchValue(value=repo_id))])


class CodeStore:
    def __init__(self, client: QdrantClient | None = None, collection: str = "code_chunks"):
        if client is None:
            url = os.environ.get("QDRANT_URL")
            client = QdrantClient(url=url) if url else QdrantClient(":memory:")
        self.client = client
        self.collection = collection

    def ensure_collection(self, dim: int):
        if not self.client.collection_exists(self.collection):
            self.client.create_collection(
                self.collection,
                vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
            )

    def replace_repo(self, repo_id: str, chunks: list[Chunk], vectors: list[list[float]]):
        """Re-indexing a repo replaces its old chunks, so deleted/renamed
        code doesn't linger in search results."""
        self.ensure_collection(len(vectors[0]) if vectors else 1)
        self.client.delete(self.collection, points_selector=_repo_filter(repo_id))
        if not chunks:
            return
        points = [
            PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{repo_id}:{c.file_path}:{c.start_line}:{c.end_line}")),
                vector=vec,
                payload={
                    "repo_id": repo_id,
                    "file_path": c.file_path,
                    "language": c.language,
                    "start_line": c.start_line,
                    "end_line": c.end_line,
                    "text": c.text,
                },
            )
            for c, vec in zip(chunks, vectors)
        ]
        self.client.upsert(self.collection, points=points)

    def search(self, repo_id: str, vector: list[float], k: int) -> list[dict]:
        if not self.client.collection_exists(self.collection):
            return []
        res = self.client.query_points(
            self.collection, query=vector, query_filter=_repo_filter(repo_id),
            limit=k, with_payload=True,
        )
        return [{**p.payload, "score": p.score} for p in res.points]

    def count(self, repo_id: str) -> int:
        if not self.client.collection_exists(self.collection):
            return 0
        return self.client.count(
            self.collection, count_filter=_repo_filter(repo_id), exact=True
        ).count


_cached: CodeStore | None = None


def get_store() -> CodeStore:
    global _cached
    if _cached is None:
        _cached = CodeStore()
    return _cached