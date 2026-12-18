"""Эмбеддинги через OpenAI-совместимый API и имитатор для тестов."""

from __future__ import annotations

import hashlib
import math
from typing import Protocol

import httpx

from app.config import Settings, get_settings


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class OpenAICompatibleEmbedder:
    """BGE-M3 / любой OpenAI-совместимый /v1/embeddings."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.model_name = self.settings.embedding_model

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        headers = {"Content-Type": "application/json"}
        key = self.settings.llm_api_key.strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"

        url = self.settings.llm_base_url.rstrip("/") + "/embeddings"
        with httpx.Client(timeout=120.0) as client:
            response = client.post(
                url,
                headers=headers,
                json={"model": self.settings.embedding_model, "input": texts},
            )
            response.raise_for_status()
            payload = response.json()

        items = sorted(payload["data"], key=lambda row: row["index"])
        vectors = [list(map(float, row["embedding"])) for row in items]
        dim = self.settings.embedding_dim
        for vector in vectors:
            if len(vector) != dim:
                raise ValueError(f"expected embedding dim {dim}, got {len(vector)}")
        return vectors


class FakeEmbedder:
    """Детерминированные векторы фиксированной размерности без внешнего API."""

    model_name = "fake"

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        values: list[float] = []
        seed = digest
        while len(values) < self.dim:
            seed = hashlib.sha256(seed).digest()
            for byte in seed:
                values.append((byte / 255.0) * 2.0 - 1.0)
                if len(values) >= self.dim:
                    break
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        return [v / norm for v in values]


def get_embedder(settings: Settings | None = None) -> OpenAICompatibleEmbedder:
    return OpenAICompatibleEmbedder(settings)
