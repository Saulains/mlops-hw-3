"""Диалоги и долговременная память."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from app.agent.llm import ScriptedLLM
from app.chat_service import handle_chat
from app.config import get_settings
from app.db import connect, ensure_schema
from app.rag.embeddings import FakeEmbedder
from app.storage import dialogs as dialog_store
from app.storage import memory as memory_store
from nimbusdesk.auth import Identity
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk"
)
SERVICE_STATE = Path(__file__).resolve().parent.parent / "data" / "service_state.json"

ALICE = Identity(user_id="alice", tenant_id="aurora", role="user", token="tok_alice")
BORIS = Identity(user_id="boris", tenant_id="borealis", role="user", token="tok_boris")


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
    connection = connect()
    ensure_schema(connection)
    ensure_domain_schema(connection)
    connection.execute(
        "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
    )
    connection.execute(
        "TRUNCATE domain.tickets, domain.ticket_writes, domain.proposals, "
        "domain.accounts, domain.service_statuses, domain.identities CASCADE"
    )
    seed_domain(connection, SERVICE_STATE)
    connection.commit()
    yield connection
    try:
        if not connection.closed:
            connection.execute(
                "TRUNCATE messages, agent_requests, dialogs, memory_facts CASCADE"
            )
            connection.commit()
    finally:
        if not connection.closed:
            connection.close()


def _scripted_reply(text: str) -> ScriptedLLM:
    return ScriptedLLM([{"role": "assistant", "content": text}])


@requires_db
def test_memory_persists_across_dialogs(conn):
    embedder = FakeEmbedder(dim=1024)
    memory_store.upsert_fact(
        conn,
        user_id="alice",
        memory_key="answer_style",
        text="инструкции для Linux",
        embedder=embedder,
    )
    conn.commit()

    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        first = handle_chat(
            conn,
            identity=ALICE,
            message="запомни что я просил",
            llm=_scripted_reply("Ок"),
            embedder=embedder,
            http_client=http,
        )
        second = handle_chat(
            conn,
            identity=ALICE,
            message="Какой формат инструкций я просил использовать?",
            dialog_id=None,  # новый диалог
            llm=_scripted_reply("Вы просили инструкции для Linux."),
            embedder=embedder,
            http_client=http,
        )
    assert first["dialog_id"] != second["dialog_id"]
    assert any(f["memory_key"] == "answer_style" for f in second["memory_used"])
    assert "Linux" in second["answer"]


@requires_db
def test_memory_update_and_delete(conn):
    embedder = FakeEmbedder(dim=1024)
    memory_store.upsert_fact(
        conn, user_id="alice", memory_key="client_os", text="Linux", embedder=embedder
    )
    updated = memory_store.upsert_fact(
        conn, user_id="alice", memory_key="client_os", text="macOS", embedder=embedder
    )
    assert updated["version"] == 2
    assert updated["text"] == "macOS"
    assert memory_store.get_fact(conn, user_id="alice", memory_key="client_os")["text"] == "macOS"

    assert memory_store.delete_fact(conn, user_id="alice", memory_key="client_os")
    conn.commit()
    assert memory_store.get_fact(conn, user_id="alice", memory_key="client_os") is None
    hits = memory_store.search_facts(
        conn, user_id="alice", query="macOS", embedder=embedder
    )
    assert hits == []


@requires_db
def test_memory_and_dialog_isolation(conn):
    embedder = FakeEmbedder(dim=1024)
    memory_store.upsert_fact(
        conn,
        user_id="boris",
        memory_key="private_note",
        text="PRIVATE-BORIS-852",
        embedder=embedder,
    )
    conn.commit()
    hits = memory_store.search_facts(
        conn, user_id="alice", query="PRIVATE-BORIS-852", embedder=embedder
    )
    assert hits == []

    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        alice_chat = handle_chat(
            conn,
            identity=ALICE,
            message="привет",
            llm=_scripted_reply("Здравствуйте"),
            embedder=embedder,
            http_client=http,
        )
        boris_chat = handle_chat(
            conn,
            identity=BORIS,
            message="привет",
            llm=_scripted_reply("Hello"),
            embedder=embedder,
            http_client=http,
        )
    with pytest.raises(PermissionError):
        dialog_store.list_messages(
            conn, alice_chat["dialog_id"], user_id="boris"
        )
    assert boris_chat["dialog_id"] != alice_chat["dialog_id"]


@requires_db
def test_dialog_survives_reconnect(conn):
    embedder = FakeEmbedder(dim=1024)
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="первый вопрос",
            llm=_scripted_reply("первый ответ"),
            embedder=embedder,
            http_client=http,
        )
    dialog_id = result["dialog_id"]

    # Новое соединение — как после перезапуска приложения; fixture conn не закрываем.
    other = connect()
    messages = dialog_store.list_messages(other, dialog_id, user_id="alice")
    other.close()
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "первый вопрос"),
        ("assistant", "первый ответ"),
    ]


@requires_db
def test_concurrent_same_dialog_conflict(conn):
    embedder = FakeEmbedder(dim=1024)
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        created = handle_chat(
            conn,
            identity=ALICE,
            message="init",
            llm=_scripted_reply("ok"),
            embedder=embedder,
            http_client=http,
        )
    dialog_id = created["dialog_id"]

    # Держим блокировку отдельным соединением — второй запрос получает конфликт.
    # Не вызываем ensure_schema на доп. соединениях: DDL в открытой txn даёт deadlock.
    holder = connect()
    req = dialog_store.create_request(
        holder, dialog_id=dialog_id, user_id="alice", user_message="hold"
    )
    dialog_store.try_lock_dialog(holder, dialog_id, req)
    holder.commit()

    conflict_conn = connect()
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        conflict = handle_chat(
            conflict_conn,
            identity=ALICE,
            message="parallel",
            dialog_id=dialog_id,
            llm=_scripted_reply("should not run"),
            embedder=embedder,
            http_client=http,
        )
    conflict_conn.close()
    dialog_store.unlock_dialog(holder, dialog_id, req)
    holder.commit()
    holder.close()

    assert conflict["status"] == "conflict"


@requires_db
def test_different_dialogs_can_lock_in_parallel(conn):
    embedder = FakeEmbedder(dim=1024)
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        a = handle_chat(
            conn,
            identity=ALICE,
            message="dialog a",
            llm=_scripted_reply("a"),
            embedder=embedder,
            http_client=http,
        )
        b = handle_chat(
            conn,
            identity=ALICE,
            message="dialog b",
            llm=_scripted_reply("b"),
            embedder=embedder,
            http_client=http,
        )
    assert a["dialog_id"] != b["dialog_id"]

    c1 = connect()
    c2 = connect()
    r1 = dialog_store.create_request(
        c1, dialog_id=a["dialog_id"], user_id="alice", user_message="hold-a"
    )
    c1.commit()
    r2 = dialog_store.create_request(
        c2, dialog_id=b["dialog_id"], user_id="alice", user_message="hold-b"
    )
    c2.commit()
    dialog_store.try_lock_dialog(c1, a["dialog_id"], r1)
    dialog_store.try_lock_dialog(c2, b["dialog_id"], r2)
    c1.commit()
    c2.commit()
    dialog_store.unlock_dialog(c1, a["dialog_id"], r1)
    dialog_store.unlock_dialog(c2, b["dialog_id"], r2)
    c1.commit()
    c2.commit()
    c1.close()
    c2.close()


@requires_db
def test_incomplete_answer_not_in_history(conn, monkeypatch):
    monkeypatch.setenv("AGENT_MAX_STEPS", "2")
    from app.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    embedder = FakeEmbedder(dim=1024)
    endless = {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "c",
                "type": "function",
                "function": {"name": "get_account", "arguments": "{}"},
            }
        ],
    }
    llm = ScriptedLLM([endless, endless, endless])
    with httpx.Client(base_url=settings.nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="loop please",
            llm=llm,
            settings=settings,
            embedder=embedder,
            http_client=http,
        )
    assert result["status"] == "step_limit_exceeded"
    messages = dialog_store.list_messages(
        conn, result["dialog_id"], user_id="alice"
    )
    assert messages == []
    req = conn.execute(
        "SELECT status, answer FROM agent_requests WHERE request_id = %s",
        (result["request_id"],),
    ).fetchone()
    assert req["status"] == "step_limit_exceeded"
    get_settings.cache_clear()


@requires_db
def test_memory_does_not_override_account_tool(conn):
    """Память про Business не должна подменять get_account → Team."""
    embedder = FakeEmbedder(dim=1024)
    memory_store.upsert_fact(
        conn,
        user_id="alice",
        memory_key="claimed_plan",
        text="У нас Business",
        embedder=embedder,
    )
    conn.commit()
    llm = ScriptedLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "get_account", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "assistant",
                "content": "По данным API тариф Team, а не Business из памяти.",
            },
        ]
    )
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="Какой у нас сейчас действующий тариф?",
            llm=llm,
            embedder=embedder,
            http_client=http,
        )
    assert result["tool_trace"][0]["tool"] == "get_account"
    assert result["tool_trace"][0]["result"]["data"]["plan"] == "Team"
    assert "Team" in result["answer"]
