"""Доступ NimbusDesk к PostgreSQL (схема domain)."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

_SCHEMA = Path(__file__).resolve().parent.parent / "docker" / "postgres" / "init" / "03_domain.sql"


def database_url() -> str:
    return os.environ.get(
        "DATABASE_URL",
        "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk",
    )


def connect() -> psycopg.Connection:
    return psycopg.connect(database_url(), row_factory=dict_row)


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(_SCHEMA.read_text(encoding="utf-8"))
