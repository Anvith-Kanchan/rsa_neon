from __future__ import annotations

import hashlib
import logging
import math
import re
from abc import ABC, abstractmethod
from typing import Sequence

import requests

from app.config import Settings

logger = logging.getLogger("acko.embeddings")
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class EmbeddingProvider(ABC):
    model_name: str
    dimensions: int

    @abstractmethod
    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Generates L2-normalized embedding vectors for the given texts."""

    def embed_query(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]


class DeterministicHashEmbeddingProvider(EmbeddingProvider):
    """Fast, zero-network deterministic n-gram hashing embedder for offline tests & CI."""

    def __init__(self, *, dimensions: int = 384, model_name: str = "hash-deterministic-384") -> None:
        self.dimensions = dimensions
        self.model_name = model_name

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            vec[0] = 1.0
            return vec

        features: list[str] = list(tokens)
        for i in range(len(tokens) - 1):
            features.append(f"{tokens[i]}_{tokens[i + 1]}")
        for tok in tokens:
            if len(tok) >= 4:
                features.append(f"pre:{tok[:4]}")

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            weight = 1.5 if "_" in feat else 1.0
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class LocalSentenceTransformerProvider(EmbeddingProvider):
    """Local sentence-transformers provider (default all-MiniLM-L6-v2, 384 dims)."""

    def __init__(
        self,
        *,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        revision: str = "main",
        dimensions: int = 384,
    ) -> None:
        self._model_id = model_name
        self.revision = revision
        self.model_name = f"{model_name}@{revision}"
        self.dimensions = dimensions
        self._model = None

    def _load_model(self):
        if self._model is not None:
            return self._model
        from sentence_transformers import SentenceTransformer
        self._model = SentenceTransformer(self._model_id, revision=self.revision)
        return self._model

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load_model()
        raw = model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
        vectors = [[float(value) for value in row.tolist()] for row in raw]
        if len(vectors) != len(texts):
            raise RuntimeError(f"Embedding provider returned {len(vectors)} vectors for {len(texts)} texts.")
        for index, vector in enumerate(vectors):
            if len(vector) != self.dimensions:
                raise RuntimeError(
                    f"Embedding dimension mismatch at item {index}: expected {self.dimensions}, got {len(vector)}."
                )
            if not all(math.isfinite(value) for value in vector):
                raise RuntimeError(f"Embedding provider returned a non-finite value at item {index}.")
        return vectors


class OpenAICompatibleEmbeddingProvider(EmbeddingProvider):
    """OpenAI-compatible /v1/embeddings HTTP provider."""

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str,
        dimensions: int,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: int = 20,
    ) -> None:
        if not api_key:
            raise ValueError("EMBEDDING_API_KEY must be set when EMBEDDING_PROVIDER=openai.")
        self.api_key = api_key
        self.model_name = model_name
        self.dimensions = dimensions
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        resp = requests.post(
            f"{self.base_url}/embeddings",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model_name,
                "input": list(texts),
                "dimensions": self.dimensions,
            },
            timeout=self.timeout_seconds,
        )
        resp.raise_for_status()
        payload = resp.json()
        data = sorted(payload["data"], key=lambda item: item["index"])
        if len(data) != len(texts):
            raise RuntimeError(f"Embedding API returned {len(data)} vectors for {len(texts)} texts.")
        vectors: list[list[float]] = []
        for item in data:
            vec = [float(v) for v in item["embedding"]]
            if len(vec) != self.dimensions:
                raise RuntimeError(
                    f"Embedding dimension mismatch: expected {self.dimensions}, got {len(vec)}."
                )
            if not all(math.isfinite(value) for value in vec):
                raise RuntimeError("Embedding API returned a non-finite vector value.")
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return vectors


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    provider = settings.embedding_provider
    if provider == "hash":
        return DeterministicHashEmbeddingProvider(
            dimensions=settings.embedding_dimensions,
            model_name=f"hash-deterministic-{settings.embedding_dimensions}",
        )
    if provider == "openai":
        return OpenAICompatibleEmbeddingProvider(
            api_key=settings.embedding_api_key,
            model_name=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            base_url=settings.embedding_api_base_url,
        )
    return LocalSentenceTransformerProvider(
        model_name=settings.embedding_model,
        revision=settings.embedding_model_revision,
        dimensions=settings.embedding_dimensions,
    )
