"""Разрушительные тесты только на nimbusdesk_test и nimbusdesk-test."""

from __future__ import annotations

import os
from urllib.parse import unquote, urlparse

import pytest


def db_name(url: str) -> str:
    path = unquote(urlparse(url).path or "").lstrip("/")
    return path.split("/", 1)[0]


def host_name(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def isolation_error() -> str | None:
    db_url = (os.environ.get("DATABASE_URL") or "").strip()
    nd_url = (os.environ.get("NIMBUSDESK_URL") or "").strip()
    if not db_url:
        return "DATABASE_URL не задан"
    if not nd_url:
        return "NIMBUSDESK_URL не задан"
    if db_name(db_url) != "nimbusdesk_test":
        return "DATABASE_URL должна указывать на nimbusdesk_test"
    if host_name(nd_url) != "nimbusdesk-test":
        return "NIMBUSDESK_URL должна указывать на nimbusdesk-test"
    from app.config import get_settings
    from nimbusdesk.db import database_url as nimbusdesk_database_url

    if db_name(get_settings().database_url) != "nimbusdesk_test":
        return "подключение приложения указывает не на nimbusdesk_test"
    if db_name(nimbusdesk_database_url()) != "nimbusdesk_test":
        return "подключение NimbusDesk указывает не на nimbusdesk_test"
    if host_name(get_settings().nimbusdesk_url) != "nimbusdesk-test":
        return "NIMBUSDESK_URL приложения указывает не на nimbusdesk-test"
    return None


def require_test_database() -> None:
    error = isolation_error()
    if error:
        pytest.fail(error)
    import psycopg

    db_url = (os.environ.get("DATABASE_URL") or "").strip()
    try:
        with psycopg.connect(db_url, connect_timeout=3) as conn:
            row = conn.execute("SELECT current_database()").fetchone()
    except Exception as exc:
        pytest.fail(f"не удалось проверить тестовую БД: {exc}")
    actual = row[0] if row else ""
    if actual != "nimbusdesk_test":
        pytest.fail(f"фактическая БД {actual or '?'}")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "requires_db: интеграционный тест с TRUNCATE тестовой БД"
    )


@pytest.fixture(autouse=True)
def _guard_truncate_fixtures(request: pytest.FixtureRequest) -> None:
    if "conn" in request.fixturenames or request.node.get_closest_marker("requires_db"):
        require_test_database()
