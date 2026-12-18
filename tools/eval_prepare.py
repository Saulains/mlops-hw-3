"""Создаёт БД nimbusdesk_eval и один раз заливает knowledge+domain (без удаления тома)."""

from __future__ import annotations

import os
import sys

import psycopg
from psycopg.rows import dict_row

from app.config import get_settings
from app.db import ensure_schema
from app.rag.indexer import index_knowledge
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain

ADMIN_URL = os.environ.get(
    "DATABASE_ADMIN_URL",
    "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk",
)
EVAL_DB = os.environ.get("EVAL_DB_NAME", "nimbusdesk_eval")


def main() -> int:
    settings = get_settings()
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (EVAL_DB,)
        ).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{EVAL_DB}"')
            print(f"created database {EVAL_DB}")
        else:
            print(f"database {EVAL_DB} already exists")

    eval_url = ADMIN_URL.rsplit("/", 1)[0] + f"/{EVAL_DB}"
    with psycopg.connect(eval_url, row_factory=dict_row) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.commit()
        ensure_schema(conn)
        ensure_domain_schema(conn)
        conn.execute(
            "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
        )
        conn.execute(
            "TRUNCATE domain.tickets, domain.ticket_writes, domain.proposals, "
            "domain.accounts, domain.service_statuses, domain.identities CASCADE"
        )
        conn.execute("TRUNCATE knowledge_chunks")
        rag = index_knowledge(
            conn,
            path=settings.resolve_knowledge_path(),
            settings=settings,
            commit=False,
        )
        domain = seed_domain(conn, settings.resolve_service_state_path())
        conn.commit()
    print({"knowledge": rag, "domain": domain, "database": EVAL_DB})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
