CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id BIGSERIAL PRIMARY KEY,
    document_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    chunk_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL,
    status TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    tenant_id TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding vector(1024) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (document_id, version, chunk_id)
);

CREATE INDEX IF NOT EXISTS knowledge_chunks_active_doc_idx
    ON knowledge_chunks (document_id, version)
    WHERE is_active;

CREATE INDEX IF NOT EXISTS knowledge_chunks_embedding_idx
    ON knowledge_chunks
    USING hnsw (embedding vector_cosine_ops);
