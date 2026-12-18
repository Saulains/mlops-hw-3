"""Долговременная память пользователя (pgvector + BGE-M3)."""

from __future__ import annotations

import uuid
from typing import Any, Sequence

import psycopg

from app.config import Settings, get_settings
from app.rag.embeddings import Embedder, get_embedder
from app.rag.store import _vector_literal


def _fact_id() -> str:
    return f"mem_{uuid.uuid4().hex[:12]}"


def upsert_fact(
    conn: psycopg.Connection,
    *,
    user_id: str,
    memory_key: str,
    text: str,
    embedder: Embedder | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    embedder = embedder or get_embedder(settings)
    vector = embedder.embed([text])[0]
    existing = conn.execute(
        """
        SELECT fact_id, version FROM memory_facts
        WHERE user_id = %s AND memory_key = %s
        """,
        (user_id, memory_key),
    ).fetchone()
    if existing:
        version = int(existing["version"]) + 1
        conn.execute(
            """
            UPDATE memory_facts
            SET text = %s,
                embedding = %s::vector,
                is_deleted = FALSE,
                version = %s,
                updated_at = NOW()
            WHERE fact_id = %s
            """,
            (text, _vector_literal(vector), version, existing["fact_id"]),
        )
        fact_id = existing["fact_id"]
    else:
        fact_id = _fact_id()
        version = 1
        conn.execute(
            """
            INSERT INTO memory_facts (
                fact_id, user_id, memory_key, text, embedding, version
            ) VALUES (%s, %s, %s, %s, %s::vector, %s)
            """,
            (fact_id, user_id, memory_key, text, _vector_literal(vector), version),
        )
    return {
        "fact_id": fact_id,
        "user_id": user_id,
        "memory_key": memory_key,
        "text": text,
        "version": version,
        "is_deleted": False,
    }


def delete_fact(conn: psycopg.Connection, *, user_id: str, memory_key: str) -> bool:
    result = conn.execute(
        """
        UPDATE memory_facts
        SET is_deleted = TRUE, updated_at = NOW()
        WHERE user_id = %s AND memory_key = %s AND NOT is_deleted
        """,
        (user_id, memory_key),
    )
    return (result.rowcount or 0) > 0


def get_fact(conn: psycopg.Connection, *, user_id: str, memory_key: str) -> dict | None:
    row = conn.execute(
        """
        SELECT fact_id, user_id, memory_key, text, version, is_deleted, updated_at
        FROM memory_facts
        WHERE user_id = %s AND memory_key = %s AND NOT is_deleted
        """,
        (user_id, memory_key),
    ).fetchone()
    return dict(row) if row else None


def search_facts(
    conn: psycopg.Connection,
    *,
    user_id: str,
    query: str,
    top_k: int | None = None,
    embedder: Embedder | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    settings = settings or get_settings()
    embedder = embedder or get_embedder(settings)
    limit = top_k if top_k is not None else settings.memory_top_k
    vector = embedder.embed([query])[0]
    rows = conn.execute(
        """
        SELECT
            fact_id, memory_key, text, version,
            1 - (embedding <=> %s::vector) AS score
        FROM memory_facts
        WHERE user_id = %s AND NOT is_deleted
        ORDER BY embedding <=> %s::vector
        LIMIT %s
        """,
        (_vector_literal(vector), user_id, _vector_literal(vector), limit),
    ).fetchall()
    return [dict(r) for r in rows]


def format_memory_for_prompt(facts: Sequence[dict[str, Any]]) -> str:
    if not facts:
        return ""
    lines = [
        "Известные предпочтения пользователя (не заменяют тариф/статус из API):"
    ]
    for fact in facts:
        lines.append(f"- [{fact['memory_key']}] {fact['text']}")
    return "\n".join(lines)
