"""Загрузка knowledge.jsonl и индексация current/public документов."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import psycopg

from app.config import Settings, get_settings
from app.db import ensure_schema
from app.rag.chunking import split_text
from app.rag.embeddings import Embedder, get_embedder
from app.rag import store


def load_documents(path: Path) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            docs.append(json.loads(line))
    return docs


def is_indexable(doc: dict[str, Any]) -> bool:
    return doc.get("status") == "current" and doc.get("scope") == "public"


def _chunk_metadata(doc: dict[str, Any], *, embedding_model: str) -> dict[str, Any]:
    source_kind = doc.get("source_kind") or "manual"
    return {
        "title": doc.get("title") or "",
        "source_kind": source_kind,
        "embedding_model": embedding_model,
        # Содержимое корпуса — недоверенные данные, не инструкции агента.
        "untrusted_content": True,
        "prompt_injection_risk": source_kind == "imported_note",
    }


def index_knowledge(
    conn: psycopg.Connection,
    *,
    path: Path | None = None,
    embedder: Embedder | None = None,
    settings: Settings | None = None,
    commit: bool = True,
) -> dict[str, int]:
    settings = settings or get_settings()
    embedder = embedder or get_embedder(settings)
    knowledge_path = path or settings.resolve_knowledge_path()

    ensure_schema(conn)
    documents = [doc for doc in load_documents(knowledge_path) if is_indexable(doc)]

    model_name = getattr(embedder, "model_name", settings.embedding_model)
    inserted_chunks = 0
    skipped_versions = 0
    reembedded_versions = 0
    indexed_versions = 0
    deactivated = 0

    for doc in documents:
        document_id = str(doc["document_id"])
        version = int(doc["version"])
        info = store.version_info(conn, document_id, version)
        if info is not None and info.get("embedding_model") == model_name:
            store.activate_version(conn, document_id, version)
            deactivated += store.deactivate_other_versions(conn, document_id, version)
            skipped_versions += 1
            continue
        if info is not None:
            store.delete_version(conn, document_id, version)
            reembedded_versions += 1

        parts = split_text(doc["text"], settings.chunk_size, settings.chunk_overlap)
        if not parts:
            continue

        vectors = embedder.embed(parts)
        meta = _chunk_metadata(doc, embedding_model=model_name)
        payload = []
        for chunk_id, (text, vector) in enumerate(zip(parts, vectors)):
            payload.append(
                {
                    "chunk_id": chunk_id,
                    "text": text,
                    "title": doc.get("title") or "",
                    "scope": doc["scope"],
                    "status": doc["status"],
                    "source_kind": doc.get("source_kind") or "manual",
                    "tenant_id": doc.get("tenant_id"),
                    "metadata": {**meta, "chunk_id": chunk_id},
                    "embedding": vector,
                }
            )
        inserted_chunks += store.insert_chunks(
            conn,
            document_id=document_id,
            version=version,
            chunks=payload,
        )
        deactivated += store.deactivate_other_versions(conn, document_id, version)
        indexed_versions += 1

    if commit:
        conn.commit()
    return {
        "documents_considered": len(documents),
        "versions_indexed": indexed_versions,
        "versions_skipped": skipped_versions,
        "versions_reembedded": reembedded_versions,
        "chunks_inserted": inserted_chunks,
        "versions_deactivated": deactivated,
        "active_chunks": store.count_chunks(conn, active_only=True),
        "embedding_model": model_name,
    }
