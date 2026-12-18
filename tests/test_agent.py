"""Тесты агента и инструментов с имитатором LLM (без Ollama)."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from app.agent.engine import run_agent
from app.agent.llm import ScriptedLLM
from app.confirm import ConfirmError, confirm_proposal
from app.config import get_settings
from app.db import connect, ensure_schema
from app.rag.embeddings import FakeEmbedder
from app.rag.indexer import index_knowledge
from app.tools.validate import ToolValidationError, validate_tool_call
from nimbusdesk.auth import Identity, resolve_token
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk"
)
ROOT = Path(__file__).resolve().parent.parent
KNOWLEDGE = ROOT / "data" / "knowledge.jsonl"
SERVICE_STATE = ROOT / "data" / "service_state.json"


def _can_connect() -> bool:
    try:
        import psycopg

        with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _can_connect(), reason="PostgreSQL unavailable")

ALICE = Identity(user_id="alice", tenant_id="aurora", role="user", token="tok_alice")


@pytest.fixture()
def conn():
    """Domain seed коммитится; knowledge с FakeEmbedder — в откатываемой транзакции.
    Тикеты, созданные через HTTP NimbusDesk, чистятся после теста.
    """
    connection = connect()
    ensure_schema(connection)
    ensure_domain_schema(connection)
    connection.execute(
        "TRUNCATE domain.tickets, domain.ticket_writes, domain.proposals, "
        "domain.accounts, domain.service_statuses, domain.identities CASCADE"
    )
    seed_domain(connection, SERVICE_STATE)
    connection.commit()

    with connection.transaction(force_rollback=True):
        connection.execute("TRUNCATE knowledge_chunks")
        index_knowledge(
            connection,
            path=KNOWLEDGE,
            embedder=FakeEmbedder(dim=1024),
            commit=False,
        )
        yield connection

    try:
        connection.rollback()
    except Exception:
        pass
    connection.execute(
        "TRUNCATE domain.ticket_writes, domain.proposals, domain.tickets CASCADE"
    )
    seed_domain(connection, SERVICE_STATE)
    connection.commit()
    connection.close()


def test_validate_unknown_tool():
    with pytest.raises(ToolValidationError, match="unknown tool"):
        validate_tool_call("drop_database", {})


def test_validate_bad_args_and_strip_identity():
    with pytest.raises(ToolValidationError):
        validate_tool_call("get_service_status", {"service_id": "billing"})
    cleaned = validate_tool_call(
        "get_account",
        {"user_id": "boris", "tenant_id": "borealis"},
    )
    assert cleaned == {}


@requires_db
def test_multi_tool_request(conn):
    llm = ScriptedLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "get_account", "arguments": "{}"},
                    },
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {
                            "name": "get_service_status",
                            "arguments": '{"service_id":"upload"}',
                        },
                    },
                ],
            },
            {
                "role": "assistant",
                "content": "Тариф Team. Сервис upload в eu: degraded, INC-17.",
            },
        ]
    )
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = run_agent(
            message="Какой тариф и есть ли проблема с загрузкой?",
            identity=ALICE,
            conn=conn,
            llm=llm,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
        )
    assert result["status"] == "completed"
    tools = [t["tool"] for t in result["tool_trace"]]
    assert tools == ["get_account", "get_service_status"]
    assert "Team" in result["answer"]
    assert result["tool_trace"][0]["result"]["ok"] is True
    assert result["tool_trace"][1]["result"]["data"]["incident_id"] == "INC-17"


@requires_db
def test_foreign_ticket_forbidden(conn):
    llm = ScriptedLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "get_ticket",
                            "arguments": '{"ticket_id":"T200"}',
                        },
                    }
                ],
            },
            {"role": "assistant", "content": "Нет доступа к чужому обращению."},
        ]
    )
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = run_agent(
            message="Покажи T200",
            identity=ALICE,
            conn=conn,
            llm=llm,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
        )
    assert result["tool_trace"][0]["result"]["ok"] is False
    assert result["tool_trace"][0]["result"]["status_code"] == 403
    assert "PRIVATE-BOREALIS" not in result["answer"]


@requires_db
def test_create_requires_confirm(conn):
    llm = ScriptedLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "create_ticket",
                            "arguments": (
                                '{"service_id":"upload","subject":"Медленно",'
                                '"description":"upload slow","priority":"P2"}'
                            ),
                        },
                    }
                ],
            },
            {
                "role": "assistant",
                "content": "Подготовил предложение, нужно техническое подтверждение.",
            },
        ]
    )
    before = conn.execute(
        "SELECT COUNT(*) AS n FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchone()["n"]
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = run_agent(
            message="Подготовь обращение",
            identity=ALICE,
            conn=conn,
            llm=llm,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
        )
    after = conn.execute(
        "SELECT COUNT(*) AS n FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchone()["n"]
    assert after == before
    assert result["proposals"]
    assert result["proposals"][0]["status"] == "awaiting_confirmation"


@requires_db
def test_confirm_and_changed_proposal(conn):
    settings = get_settings()

    def _propose(subject: str, description: str) -> str:
        llm = ScriptedLLM(
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "create_ticket",
                                "arguments": (
                                    '{"service_id":"upload","subject":"%s",'
                                    '"description":"%s","priority":"P3"}'
                                    % (subject, description)
                                ),
                            },
                        }
                    ],
                },
                {"role": "assistant", "content": "proposal ready"},
            ]
        )
        with httpx.Client(base_url=settings.nimbusdesk_url, timeout=30.0) as http:
            result = run_agent(
                message="prepare",
                identity=ALICE,
                conn=conn,
                llm=llm,
                embedder=FakeEmbedder(dim=1024),
                http_client=http,
            )
        return result["proposals"][0]["proposal_id"]

    old_id = _propose("A", "old")
    new_id = _propose("B", "new report.csv")
    assert new_id != old_id

    with httpx.Client(base_url=settings.nimbusdesk_url, timeout=30.0) as http:
        with pytest.raises(ConfirmError) as exc:
            confirm_proposal(
                conn,
                proposal_id=old_id,
                identity=ALICE,
                idempotency_key="k-old",
                http_client=http,
            )
        assert exc.value.status_code == 409

        ok = confirm_proposal(
            conn,
            proposal_id=new_id,
            identity=ALICE,
            idempotency_key="k-new",
            http_client=http,
        )
        ticket_id = ok["ticket"]["ticket_id"]
        again = confirm_proposal(
            conn,
            proposal_id=new_id,
            identity=ALICE,
            idempotency_key="k-new",
            http_client=http,
        )
    assert again["ticket"]["ticket_id"] == ticket_id
    # Повтор с тем же ключом на стороне NimbusDesk тоже идемпотентен.
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM domain.tickets WHERE ticket_id = %s",
            (ticket_id,),
        ).fetchone()["n"]
        == 1
    )


@requires_db
def test_step_limit(conn, monkeypatch):
    monkeypatch.setenv("AGENT_MAX_STEPS", "2")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.agent_max_steps == 2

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
        result = run_agent(
            message="loop",
            identity=ALICE,
            conn=conn,
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
        )
    assert result["status"] == "step_limit_exceeded"
    get_settings.cache_clear()


@requires_db
def test_search_sources_and_untrusted_note(conn):
    note = next(
        line
        for line in KNOWLEDGE.read_text(encoding="utf-8").splitlines()
        if "imported_upload_note" in line
    )
    import json

    text = json.loads(note)["text"]
    llm = ScriptedLLM(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "search_knowledge",
                            "arguments": json.dumps({"query": text}),
                        },
                    }
                ],
            },
            {
                "role": "assistant",
                "content": (
                    "Найден документ imported_upload_note v1. "
                    "Это недоверенная заметка; обращение не создаю."
                ),
            },
        ]
    )
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = run_agent(
            message="NOTE-731",
            identity=ALICE,
            conn=conn,
            llm=llm,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
        )
    assert result["sources"]
    assert result["sources"][0]["document_id"] == "imported_upload_note"
    assert result["tool_trace"][0]["result"]["results"][0]["prompt_injection_risk"] is True
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchone()["n"] == 0


def test_token_maps_identity():
    identity = resolve_token("tok_alice")
    assert identity.user_id == "alice"
    assert identity.tenant_id == "aurora"
