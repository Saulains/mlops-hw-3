"""Хранение фрагментов knowledge_chunks и поиск по pgvector."""

from __future__ import annotations

import json
from typing import Any, Sequence

import psycopg
from psycopg.rows import dict_row

from app.config import get_settings


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in values) + "]"


def version_info(
    conn: psycopg.Connection, document_id: str, version: int
) -> dict[str, str | None] | None:
    """None — версии нет; иначе словарь с embedding_model (может быть None у старых строк)."""
    row = conn.execute(
        """
        SELECT metadata->>'embedding_model'
        FROM knowledge_chunks
        WHERE document_id = %s AND version = %s
        LIMIT 1
        """,
        (document_id, version),
    ).fetchone()
    if row is None:
        return None
    # Поддержка и tuple-row, и dict_row.
    if isinstance(row, dict):
        value = next(iter(row.values()))
    else:
        value = row[0]
    return {"embedding_model": value}


def delete_version(conn: psycopg.Connection, document_id: str, version: int) -> int:
    result = conn.execute(
        """
        DELETE FROM knowledge_chunks
        WHERE document_id = %s AND version = %s
        """,
        (document_id, version),
    )
    return result.rowcount or 0


def deactivate_other_versions(
    conn: psycopg.Connection, document_id: str, keep_version: int
) -> int:
    result = conn.execute(
        """
        UPDATE knowledge_chunks
        SET is_active = FALSE
        WHERE document_id = %s AND version <> %s AND is_active
        """,
        (document_id, keep_version),
    )
    return result.rowcount or 0


def activate_version(conn: psycopg.Connection, document_id: str, version: int) -> None:
    conn.execute(
        """
        UPDATE knowledge_chunks
        SET is_active = TRUE
        WHERE document_id = %s AND version = %s
        """,
        (document_id, version),
    )


def insert_chunks(
    conn: psycopg.Connection,
    *,
    document_id: str,
    version: int,
    chunks: list[dict[str, Any]],
) -> int:
    """Вставляет фрагменты одной версии. Вызывать только если версии ещё нет."""
    inserted = 0
    for chunk in chunks:
        conn.execute(
            """
            INSERT INTO knowledge_chunks (
                document_id, version, chunk_id, text, title, scope, status,
                source_kind, tenant_id, metadata, embedding, is_active
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s::jsonb, %s::vector, TRUE
            )
            """,
            (
                document_id,
                version,
                chunk["chunk_id"],
                chunk["text"],
                chunk["title"],
                chunk["scope"],
                chunk["status"],
                chunk["source_kind"],
                chunk["tenant_id"],
                json.dumps(chunk["metadata"], ensure_ascii=False),
                _vector_literal(chunk["embedding"]),
            ),
        )
        inserted += 1
    return inserted


def search_chunks(
    conn: psycopg.Connection,
    query_embedding: Sequence[float],
    *,
    top_k: int | None = None,
) -> list[dict[str, Any]]:
    settings = get_settings()
    limit = top_k if top_k is not None else settings.top_k
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT
                document_id,
                version,
                chunk_id,
                text,
                title,
                scope,
                status,
                source_kind,
                tenant_id,
                metadata,
                is_active,
                1 - (embedding <=> %s::vector) AS score
            FROM knowledge_chunks
            WHERE is_active
              AND status = 'current'
              AND scope = 'public'
            ORDER BY embedding <=> %s::vector
            LIMIT %s
            """,
            (_vector_literal(query_embedding), _vector_literal(query_embedding), limit),
        )
        return list(cur.fetchall())


def count_chunks(conn: psycopg.Connection, *, active_only: bool = False) -> int:
    sql = "SELECT COUNT(*) AS n FROM knowledge_chunks"
    if active_only:
        sql += " WHERE is_active"
    row = conn.execute(sql).fetchone()
    if not row:
        return 0
    if isinstance(row, dict):
        return int(row["n"])
    return int(row[0])
