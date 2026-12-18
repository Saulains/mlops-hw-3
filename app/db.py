"""Подключение к PostgreSQL и применение схем приложения."""

from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.config import get_settings

_INIT = Path(__file__).resolve().parent.parent / "docker" / "postgres" / "init"
_SCHEMA_FILES = (
    _INIT / "02_knowledge_chunks.sql",
    _INIT / "04_dialogs_memory.sql",
)


def connect() -> psycopg.Connection:
    return psycopg.connect(get_settings().database_url, row_factory=dict_row)


def ensure_schema(conn: psycopg.Connection | None = None) -> None:
    """Создаёт таблицы knowledge/dialogs/memory. Commit делает вызывающий код."""
    own = conn is None
    if own:
        conn = connect()
    try:
        for path in _SCHEMA_FILES:
            conn.execute(path.read_text(encoding="utf-8"))
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()
