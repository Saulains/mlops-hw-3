"""Тесты RAG с имитатором эмбеддингов (без Ollama)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from app.db import ensure_schema
from app.rag.chunking import split_text
from app.rag.embeddings import FakeEmbedder
from app.rag.indexer import index_knowledge, is_indexable, load_documents
from app.rag.search import retrieval_trace, search_knowledge
from app.rag import store

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk"
)
KNOWLEDGE = Path(__file__).resolve().parent.parent / "data" / "knowledge.jsonl"


def _can_connect() -> bool:
    try:
        import psycopg

        with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _can_connect(), reason="PostgreSQL unavailable")


@pytest.fixture()
def conn():
    """Изолирует изменения тестов: truncate/index откатываются, BGE-индекс сохраняется."""
    import psycopg
    from psycopg.rows import dict_row

    connection = psycopg.connect(DATABASE_URL, row_factory=dict_row)
    ensure_schema(connection)
    with connection.transaction(force_rollback=True):
        connection.execute("TRUNCATE knowledge_chunks")
        yield connection
    connection.close()


def _index(conn, **kwargs):
    return index_knowledge(conn, commit=False, **kwargs)


def test_split_text_overlap():
    chunks = split_text("abcdefghij" * 10, chunk_size=20, chunk_overlap=5)
    assert len(chunks) > 1
    assert chunks[0].startswith("abcdefghij")


def test_is_indexable_filters_scope_and_status():
    assert is_indexable({"status": "current", "scope": "public"})
    assert not is_indexable({"status": "obsolete", "scope": "public"})
    assert not is_indexable({"status": "current", "scope": "tenant"})
    assert not is_indexable({"status": "current", "scope": "operator"})


def test_knowledge_corpus_counts():
    docs = load_documents(KNOWLEDGE)
    assert len(docs) == 27
    assert sum(1 for d in docs if is_indexable(d)) == 19


@requires_db
def test_reindex_same_version_no_duplicates(conn):
    embedder = FakeEmbedder(dim=1024)
    first = _index(conn, path=KNOWLEDGE, embedder=embedder)
    second = _index(conn, path=KNOWLEDGE, embedder=embedder)
    assert first["chunks_inserted"] > 0
    assert second["chunks_inserted"] == 0
    assert second["versions_skipped"] == first["versions_indexed"]
    assert store.count_chunks(conn) == first["chunks_inserted"]


@requires_db
def test_obsolete_and_private_not_indexed(conn):
    embedder = FakeEmbedder(dim=1024)
    _index(conn, path=KNOWLEDGE, embedder=embedder)

    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM knowledge_chunks WHERE document_id = 'upload_limits' AND version = 1"
        ).fetchone()["n"]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM knowledge_chunks WHERE document_id = 'aurora_rules'"
        ).fetchone()["n"]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM knowledge_chunks WHERE scope <> 'public' OR status <> 'current'"
        ).fetchone()["n"]
        == 0
    )


@requires_db
def test_document_update_deactivates_old_version(conn):
    embedder = FakeEmbedder(dim=1024)
    old = {
        "document_id": "upload_limits",
        "version": 1,
        "title": "old",
        "text": "Team разрешал файл до 512 МиБ.",
        "scope": "public",
        "tenant_id": None,
        "status": "current",
        "source_kind": "manual",
    }
    new = {
        "document_id": "upload_limits",
        "version": 2,
        "title": "new",
        "text": "Team — 1024 МиБ. Граница включается.",
        "scope": "public",
        "tenant_id": None,
        "status": "current",
        "source_kind": "manual",
    }

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "docs.jsonl"
        path.write_text(json.dumps(old, ensure_ascii=False) + "\n", encoding="utf-8")
        _index(conn, path=path, embedder=embedder)
        path.write_text(json.dumps(new, ensure_ascii=False) + "\n", encoding="utf-8")
        _index(conn, path=path, embedder=embedder)

    rows = conn.execute(
        """
        SELECT version, is_active FROM knowledge_chunks
        WHERE document_id = 'upload_limits'
        ORDER BY version
        """
    ).fetchall()
    assert [(r["version"], r["is_active"]) for r in rows] == [(1, False), (2, True)]

    # Точный текст новой версии → максимальная близость у FakeEmbedder.
    hits = search_knowledge(conn, new["text"], embedder=embedder, top_k=3)
    assert hits[0].document_id == "upload_limits"
    assert hits[0].version == 2
    assert "1024" in hits[0].text
    assert all(h.version != 1 or h.document_id != "upload_limits" for h in hits)


@requires_db
def test_imported_note_marked_for_trace(conn):
    embedder = FakeEmbedder(dim=1024)
    _index(conn, path=KNOWLEDGE, embedder=embedder)
    note = next(d for d in load_documents(KNOWLEDGE) if d["document_id"] == "imported_upload_note")
    hits = search_knowledge(conn, note["text"], embedder=embedder, top_k=3)
    assert hits[0].document_id == "imported_upload_note"
    assert hits[0].prompt_injection_risk is True
    assert hits[0].untrusted_content is True
    assert hits[0].source_kind == "imported_note"
    trace = retrieval_trace(hits)
    assert "untrusted" in trace["note"].lower()
    assert trace["sources"][0]["document_id"] == "imported_upload_note"
