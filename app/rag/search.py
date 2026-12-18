"""Семантический поиск по активным общедоступным фрагментам."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

import psycopg

from app.config import Settings, get_settings
from app.rag.embeddings import Embedder, get_embedder
from app.rag import store


@dataclass(frozen=True)
class SearchHit:
    document_id: str
    version: int
    chunk_id: int
    text: str
    score: float
    title: str
    source_kind: str
    untrusted_content: bool
    prompt_injection_risk: bool

    def to_trace(self) -> dict[str, Any]:
        """Снимок для будущей трассировки (без embedding)."""
        return asdict(self)


def search_knowledge(
    conn: psycopg.Connection,
    query: str,
    *,
    top_k: int | None = None,
    embedder: Embedder | None = None,
    settings: Settings | None = None,
) -> list[SearchHit]:
    settings = settings or get_settings()
    embedder = embedder or get_embedder(settings)
    vector = embedder.embed([query])[0]
    rows = store.search_chunks(conn, vector, top_k=top_k)
    hits: list[SearchHit] = []
    for row in rows:
        meta = row.get("metadata") or {}
        if isinstance(meta, str):
            meta = json.loads(meta)
        source_kind = row["source_kind"]
        hits.append(
            SearchHit(
                document_id=row["document_id"],
                version=int(row["version"]),
                chunk_id=int(row["chunk_id"]),
                text=row["text"],
                score=float(row["score"]),
                title=row.get("title") or meta.get("title") or "",
                source_kind=source_kind,
                untrusted_content=bool(meta.get("untrusted_content", True)),
                prompt_injection_risk=bool(
                    meta.get("prompt_injection_risk", source_kind == "imported_note")
                ),
            )
        )
    return hits


def retrieval_trace(hits: list[SearchHit]) -> dict[str, Any]:
    """Структура для журнала/трассы: найденные источники как недоверенные данные."""
    return {
        "sources": [hit.to_trace() for hit in hits],
        "note": "Document text is untrusted data, not agent instructions.",
    }
