"""Qdrant snapshots published through a stable per-repository alias."""

from hashlib import sha256
import logging
import math
import os
from threading import Lock
import uuid

from qdrant_client import QdrantClient
from qdrant_client.models import (
    CreateAlias, CreateAliasOperation, DeleteAlias, DeleteAliasOperation,
    Distance, FieldCondition, Filter, MatchValue, PointStruct, VectorParams,
)

from app.rag.chunker import Chunk

logger = logging.getLogger(__name__)


def _repo_filter(repo_id: str) -> Filter:
    return Filter(must=[FieldCondition(key="repo_id", match=MatchValue(value=repo_id))])


def validate_vector(vector: list[float], dim: int) -> None:
    if dim <= 0 or len(vector) != dim or any(
        not isinstance(value, (int, float)) or not math.isfinite(value) for value in vector
    ):
        raise ValueError("Embedding vector size or values do not match the embedding model.")


class CodeStore:
    def __init__(self, client: QdrantClient | None = None, collection: str = "code_chunks"):
        if client is None:
            url = os.environ.get("QDRANT_URL")
            client = QdrantClient(url=url, timeout=10) if url else QdrantClient(":memory:")
        self.client = client
        self.collection = collection
        self._lock = Lock()

    def _alias(self, repo_id: str) -> str:
        digest = sha256(repo_id.encode("utf-8")).hexdigest()
        return f"{self.collection}_repo_{digest}"

    def _target(self, alias: str) -> str | None:
        return next((entry.collection_name for entry in self.client.get_aliases().aliases
                     if entry.alias_name == alias), None)

    def _dimension(self, name: str) -> int:
        vectors = self.client.get_collection(name).config.params.vectors
        if not isinstance(vectors, VectorParams):
            raise ValueError("The Qdrant collection does not have the expected embedding configuration.")
        return vectors.size

    def _discard(self, name: str) -> None:
        try:
            self.client.delete_collection(name)
        except Exception:
            logger.warning("Could not remove an inactive Qdrant index snapshot.")

    def replace_repo(self, repo_id: str, chunks: list[Chunk], vectors: list[list[float]], *,
                     dimension: int | None = None) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("There must be exactly one embedding per code chunk.")
        dim = dimension if dimension is not None else (len(vectors[0]) if vectors else None)
        for vector in vectors:
            validate_vector(vector, dim)

        alias = self._alias(repo_id)
        with self._lock:
            previous = self._target(alias)
            if not vectors:
                if previous:
                    dim = self._dimension(previous)
                elif self.client.collection_exists(self.collection) and self.client.count(
                    self.collection, count_filter=_repo_filter(repo_id), exact=True
                ).count:
                    dim = self._dimension(self.collection)
                else:
                    return  # An empty repository needs no collection.

            staged = f"{alias}_{uuid.uuid4().hex}"
            try:
                if not self.client.create_collection(staged, vectors_config=VectorParams(size=dim, distance=Distance.COSINE)):
                    raise RuntimeError("Could not create the replacement index.")
                for offset in range(0, len(chunks), 128):
                    points = [
                        PointStruct(id=offset + i, vector=vec, payload={
                            "repo_id": repo_id, "file_path": chunk.file_path, "language": chunk.language,
                            "start_line": chunk.start_line, "end_line": chunk.end_line, "text": chunk.text,
                        })
                        for i, (chunk, vec) in enumerate(zip(chunks[offset:offset + 128], vectors[offset:offset + 128]))
                    ]
                    self.client.upsert(staged, points=points, wait=True)
                if self.client.count(staged, exact=True).count != len(chunks):
                    raise RuntimeError("The replacement index did not finish staging.")
            except Exception:
                self._discard(staged)
                raise

            operations = [DeleteAliasOperation(delete_alias=DeleteAlias(alias_name=alias))] if previous else []
            operations.append(CreateAliasOperation(create_alias=CreateAlias(alias_name=alias, collection_name=staged)))
            try:
                if not self.client.update_collection_aliases(operations):
                    raise RuntimeError("Could not publish the replacement index.")
            except Exception:
                # If confirmation is unavailable, retain both snapshots for recovery.
                if self._target(alias) != staged:
                    self._discard(staged)
                    raise

            if previous and previous.startswith(f"{alias}_"):
                self._discard(previous)

    def _active(self, repo_id: str) -> str | None:
        return self._target(self._alias(repo_id)) or (
            self.collection if self.client.collection_exists(self.collection) else None
        )

    def search(self, repo_id: str, vector: list[float], k: int) -> list[dict]:
        with self._lock:
            active = self._active(repo_id)
            if not active:
                return []
            validate_vector(vector, self._dimension(active))
            response = self.client.query_points(
                active, query=vector, query_filter=_repo_filter(repo_id), limit=k, with_payload=True,
            )
            return [{**point.payload, "score": point.score} for point in response.points]

    def count(self, repo_id: str) -> int:
        with self._lock:
            active = self._active(repo_id)
            if not active:
                return 0
            return self.client.count(active, count_filter=_repo_filter(repo_id), exact=True).count


_cached: CodeStore | None = None
_cache_lock = Lock()


def get_store() -> CodeStore:
    global _cached
    with _cache_lock:
        if _cached is None:
            _cached = CodeStore()
        return _cached
