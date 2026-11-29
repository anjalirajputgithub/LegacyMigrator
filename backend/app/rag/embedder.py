"""
Turns text into vectors. Hidden behind a tiny interface so the rest of the
code never cares which model is used.

- FastEmbedEmbedder: the real one. Runs locally (ONNX), no API key, free.
  Downloads a small model (~130MB) on first use.
- HashEmbedder: a fake, deterministic bag-of-words hash. NOT smart, but
  texts sharing words get similar vectors, which is enough to test the
  whole pipeline offline. Use it in tests only.

Pick with the EMBEDDER env var: "fastembed" (default) or "hash".
"""

import hashlib
import math
import os
import re
from typing import Protocol


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedEmbedder:
    def __init__(self, model: str = "BAAI/bge-small-en-v1.5"):
        from fastembed import TextEmbedding  # imported lazily: heavy dependency
        self._model = TextEmbedding(model_name=model)
        self.dim = 384

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(texts)]


class HashEmbedder:
    dim = 64

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dim
            for token in re.findall(r"\w+", text.lower()):
                idx = int(hashlib.md5(token.encode()).hexdigest(), 16) % self.dim
                vec[idx] += 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out


_cached: Embedder | None = None


def get_embedder() -> Embedder:
    global _cached
    if _cached is None:
        _cached = HashEmbedder() if os.environ.get("EMBEDDER") == "hash" else FastEmbedEmbedder()
    return _cached