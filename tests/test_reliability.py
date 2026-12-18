"""SSE, бюджеты, отмена, потеря ответа после записи."""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
import pytest

from app.agent.llm import ScriptedLLM
from app.chat_service import handle_chat, handle_chat_stream
from app.config import Settings, get_settings
from app.confirm import ConfirmError, confirm_proposal
from app.db import connect, ensure_schema
from app.rag.embeddings import FakeEmbedder
from app.storage import dialogs as dialog_store
from app.tools.proposals import create_proposal
from nimbusdesk.auth import Identity
from nimbusdesk.db import ensure_schema as ensure_domain_schema
from nimbusdesk.seed import seed_domain

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk"
)
SERVICE_STATE = Path(__file__).resolve().parent.parent / "data" / "service_state.json"
ALICE = Identity(user_id="alice", tenant_id="aurora", role="user", token="tok_alice")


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
            connection.execute(
                "TRUNCATE domain.ticket_writes, domain.proposals, domain.tickets CASCADE"
            )
            seed_domain(connection, SERVICE_STATE)
            connection.commit()
            connection.close()
    except Exception:
        pass


class SlowScriptedLLM(ScriptedLLM):
    def __init__(self, responses, delay: float = 0.3) -> None:
        super().__init__(responses)
        self.delay = delay

    def chat_stream(self, messages, *, tools=None):
        time.sleep(self.delay)
        yield from super().chat_stream(messages, tools=tools)


def _settings(**overrides) -> Settings:
    base = get_settings().model_dump()
    base.update(overrides)
    return Settings(**base)


@requires_db
def test_sse_events_and_ttft(conn, tmp_path):
    settings = _settings(tracing_enabled=True, tracing_dir=str(tmp_path))
    llm = ScriptedLLM([{"role": "assistant", "content": "привет"}])
    events = []
    with httpx.Client(base_url=settings.nimbusdesk_url, timeout=30.0) as http:
        for event in handle_chat_stream(
            conn,
            identity=ALICE,
            message="hi",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            enable_trace=True,
        ):
            events.append(event)
    types = [e["type"] for e in events]
    assert "text" in types
    assert types[-1] == "done"
    done = events[-1]
    assert done["status"] == "completed"
    assert done["ttft_ms"] is not None
    assert done["answer"] == "привет"
    traces = list(Path(tmp_path).glob("*.jsonl"))
    assert traces
    text = traces[0].read_text(encoding="utf-8")
    assert "first_text" in text
    assert "request_end" in text


@requires_db
def test_timeout_status(conn):
    settings = _settings(agent_request_timeout_sec=0.05, tracing_enabled=False)
    llm = SlowScriptedLLM([{"role": "assistant", "content": "поздно"}], delay=0.25)
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="slow",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            enable_trace=False,
        )
    assert result["status"] == "timeout"
    messages = dialog_store.list_messages(
        conn, result["dialog_id"], user_id="alice"
    )
    assert messages == []
    locked = conn.execute(
        "SELECT locked_by_request_id FROM dialogs WHERE dialog_id = %s",
        (result["dialog_id"],),
    ).fetchone()
    assert locked["locked_by_request_id"] is None


@requires_db
def test_client_cancel_unlocks_and_skips_history(conn):
    settings = _settings(tracing_enabled=False)
    state = {"cancel": False}

    def cancel_check() -> bool:
        return state["cancel"]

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
            {"role": "assistant", "content": "не должен сохраниться"},
        ]
    )
    final = None
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        for event in handle_chat_stream(
            conn,
            identity=ALICE,
            message="cancel me",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            cancel_check=cancel_check,
            enable_trace=False,
        ):
            if event.get("type") == "tool":
                state["cancel"] = True
            if event.get("type") == "done":
                final = event
    assert final is not None
    assert final["status"] == "cancelled"
    assert dialog_store.list_messages(conn, final["dialog_id"], user_id="alice") == []
    locked = conn.execute(
        "SELECT locked_by_request_id FROM dialogs WHERE dialog_id = %s",
        (final["dialog_id"],),
    ).fetchone()
    assert locked["locked_by_request_id"] is None


@requires_db
def test_lost_response_idempotent_ticket(conn):
    proposal = create_proposal(
        conn,
        identity=ALICE,
        service_id="upload",
        subject="lost-write test",
        description="проверка потери ответа",
        priority="P3",
    )
    conn.commit()
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        with pytest.raises(ConfirmError) as exc:
            confirm_proposal(
                conn,
                proposal_id=proposal["proposal_id"],
                identity=ALICE,
                idempotency_key="lost-key-1",
                http_client=http,
                simulate_lost_response=True,
            )
        assert exc.value.status_code == 502

        tickets_after_lost = conn.execute(
            "SELECT ticket_id FROM domain.tickets WHERE from_seed = FALSE"
        ).fetchall()
        assert len(tickets_after_lost) == 1
        ticket_id = tickets_after_lost[0]["ticket_id"]

        # proposal ещё pending
        row = conn.execute(
            "SELECT status, ticket_id FROM domain.proposals WHERE proposal_id = %s",
            (proposal["proposal_id"],),
        ).fetchone()
        assert row["status"] == "pending"

        recovered = confirm_proposal(
            conn,
            proposal_id=proposal["proposal_id"],
            identity=ALICE,
            idempotency_key="lost-key-1",
            http_client=http,
            simulate_lost_response=False,
        )
        conn.commit()

    assert recovered["ticket"]["ticket_id"] == ticket_id
    assert recovered["idempotent_replay"] is True
    tickets = conn.execute(
        "SELECT ticket_id FROM domain.tickets WHERE from_seed = FALSE"
    ).fetchall()
    assert len(tickets) == 1


@requires_db
def test_ttft_absent_without_text(conn, tmp_path):
    settings = _settings(
        agent_max_steps=1, tracing_enabled=True, tracing_dir=str(tmp_path)
    )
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
    llm = ScriptedLLM([endless])
    with httpx.Client(base_url=get_settings().nimbusdesk_url, timeout=30.0) as http:
        result = handle_chat(
            conn,
            identity=ALICE,
            message="only tools",
            llm=llm,
            settings=settings,
            embedder=FakeEmbedder(dim=1024),
            http_client=http,
            enable_trace=True,
        )
    assert result["status"] == "step_limit_exceeded"
    assert result.get("ttft_ms") is None
